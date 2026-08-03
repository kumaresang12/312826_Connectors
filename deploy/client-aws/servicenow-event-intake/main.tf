# Inbound ServiceNow event ingress — deployed in the CLIENT's AWS account.
#
# This is not platform infrastructure. Landscape row L2 requires inbound
# events to travel "via client AWS EventBridge (in-region)", so the edge
# that ServiceNow talks to belongs to the client, in their region, under
# their control. The platform's only footprint is an assumable role that
# can read one queue.
#
#   ServiceNow ──POST(OAuth2 bearer)──► API Gateway (JWT authorizer)
#                                            │
#                                            ▼
#                                    EventBridge custom bus
#                                            │  rule: incident + em_alert
#                                            ▼
#                                        SQS queue ──► DLQ (redrive)
#                                            │
#                                            ▼
#                        platform assumes cf_reader role, drains queue
#
# Two properties follow from the topology rather than from policy:
#
#   * Event data is on the client's own bus before anything leaves the
#     region. Residency is structural.
#   * The platform holds no ServiceNow credential for this lane, and the
#     client can revoke the platform's read access without a rotation on
#     our side.
#
# Apply with the client's own provider/backend configuration; this module
# deliberately declares no provider block.

terraform {
  required_version = ">= 1.5"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.0"
    }
  }
}

locals {
  name = "${var.name_prefix}-snow-events"

  tags = merge(var.tags, {
    ManagedBy = "terraform"
    Component = "servicenow-event-intake"
  })
}

# ---------------------------------------------------------------------------
# Queues
# ---------------------------------------------------------------------------

# The DLQ is where an event lands after `max_receive_count` failed
# deliveries. Without it a permanently unprocessable event would cycle
# forever, and the failure would be invisible until someone noticed the
# queue depth.
resource "aws_sqs_queue" "dlq" {
  name                      = "${local.name}-dlq"
  message_retention_seconds = var.dlq_retention_seconds
  sqs_managed_sse_enabled   = true
  tags                      = local.tags
}

resource "aws_sqs_queue" "events" {
  name = local.name

  # Must exceed the platform consumer's worst-case processing time for a
  # batch. Set too low, a slow batch is redelivered while still being
  # processed — which the consumer's dedup absorbs, but only by doing
  # the work twice.
  visibility_timeout_seconds = var.visibility_timeout_seconds
  message_retention_seconds  = var.retention_seconds
  sqs_managed_sse_enabled    = true

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dlq.arn
    maxReceiveCount     = var.max_receive_count
  })

  tags = local.tags
}

# ---------------------------------------------------------------------------
# EventBridge
# ---------------------------------------------------------------------------

resource "aws_cloudwatch_event_bus" "snow" {
  name = local.name
  tags = local.tags
}

# Filtering here rather than in the consumer means events outside scope
# never enter the queue at all — the client can audit exactly which
# tables leave their instance by reading this one rule.
resource "aws_cloudwatch_event_rule" "in_scope" {
  name           = "${local.name}-in-scope"
  event_bus_name = aws_cloudwatch_event_bus.snow.name
  description    = "Incident and Event Management alert events only."

  event_pattern = jsonencode({
    source = ["cf.servicenow"]
    detail = {
      table = var.event_tables
    }
  })

  tags = local.tags
}

resource "aws_cloudwatch_event_target" "to_sqs" {
  rule           = aws_cloudwatch_event_rule.in_scope.name
  event_bus_name = aws_cloudwatch_event_bus.snow.name
  arn            = aws_sqs_queue.events.arn
  target_id      = "sqs"
}

resource "aws_sqs_queue_policy" "allow_eventbridge" {
  queue_url = aws_sqs_queue.events.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "events.amazonaws.com" }
      Action    = "sqs:SendMessage"
      Resource  = aws_sqs_queue.events.arn
      Condition = {
        ArnEquals = { "aws:SourceArn" = aws_cloudwatch_event_rule.in_scope.arn }
      }
    }]
  })
}

# ---------------------------------------------------------------------------
# Platform read access
# ---------------------------------------------------------------------------

# The platform assumes this role to drain the queue. An external id is
# required: without one, any AWS principal that learns the role ARN could
# attempt the assume, which is the classic confused-deputy exposure for
# cross-account roles.
resource "aws_iam_role" "cf_reader" {
  name = "${local.name}-cf-reader"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { AWS = var.platform_principal_arn }
      Condition = {
        StringEquals = { "sts:ExternalId" = var.platform_external_id }
      }
    }]
  })

  tags = local.tags
}

# Read and delete on one queue. Nothing else — the platform cannot send,
# cannot reconfigure, and cannot see any other queue in the account.
resource "aws_iam_role_policy" "cf_reader" {
  name = "${local.name}-consume"
  role = aws_iam_role.cf_reader.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = [
        "sqs:ReceiveMessage",
        "sqs:DeleteMessage",
        "sqs:GetQueueAttributes",
        "sqs:GetQueueUrl",
      ]
      Resource = aws_sqs_queue.events.arn
    }]
  })
}

# ---------------------------------------------------------------------------
# Ingress: API Gateway -> EventBridge
# ---------------------------------------------------------------------------

# A direct AWS-service integration, so there is no Lambda to own, patch,
# or pay for. API Gateway authorises the request and puts the body on the
# bus.
resource "aws_apigatewayv2_api" "ingress" {
  name          = "${local.name}-ingress"
  protocol_type = "HTTP"
  tags          = local.tags
}

# ServiceNow authenticates with an OAuth2 bearer token; the JWT authorizer
# validates it at the edge, so an unauthenticated request never reaches
# the bus. This is the row's "OAuth2" auth model — note that it is the
# *client's* IdP that issues the token, not the platform.
resource "aws_apigatewayv2_authorizer" "oauth" {
  api_id           = aws_apigatewayv2_api.ingress.id
  authorizer_type  = "JWT"
  identity_sources = ["$request.header.Authorization"]
  name             = "${local.name}-oauth"

  jwt_configuration {
    audience = var.oauth_audiences
    issuer   = var.oauth_issuer
  }
}

resource "aws_apigatewayv2_integration" "to_eventbridge" {
  api_id              = aws_apigatewayv2_api.ingress.id
  integration_type    = "AWS_PROXY"
  integration_subtype = "EventBridge-PutEvents"
  credentials_arn     = aws_iam_role.ingress.arn

  request_parameters = {
    Source       = "cf.servicenow"
    DetailType   = "servicenow.event"
    Detail       = "$request.body"
    EventBusName = aws_cloudwatch_event_bus.snow.name
  }
}

resource "aws_apigatewayv2_route" "post_events" {
  api_id             = aws_apigatewayv2_api.ingress.id
  route_key          = "POST /events"
  target             = "integrations/${aws_apigatewayv2_integration.to_eventbridge.id}"
  authorization_type = "JWT"
  authorizer_id      = aws_apigatewayv2_authorizer.oauth.id
}

resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.ingress.id
  name        = "$default"
  auto_deploy = true

  # Throttling is the only thing standing between a runaway Business Rule
  # (a bulk update touching thousands of incidents) and an unbounded bill.
  default_route_settings {
    throttling_burst_limit = var.throttle_burst
    throttling_rate_limit  = var.throttle_rate
  }

  tags = local.tags
}

resource "aws_iam_role" "ingress" {
  name = "${local.name}-ingress"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "apigateway.amazonaws.com" }
    }]
  })

  tags = local.tags
}

resource "aws_iam_role_policy" "ingress_put_events" {
  name = "${local.name}-put-events"
  role = aws_iam_role.ingress.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "events:PutEvents"
      Resource = aws_cloudwatch_event_bus.snow.arn
    }]
  })
}
