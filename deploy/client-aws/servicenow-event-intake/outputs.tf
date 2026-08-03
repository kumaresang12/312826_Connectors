# The three values the two sides need from each other.

output "ingress_url" {
  description = "POST target for the ServiceNow REST Message."
  value       = "${aws_apigatewayv2_api.ingress.api_endpoint}/events"
}

output "queue_url" {
  description = "Set as CF_SOUTHBOUND_QUEUE_URL on the platform consumer."
  value       = aws_sqs_queue.events.url
}

output "reader_role_arn" {
  description = "Set as CF_SOUTHBOUND_ROLE_ARN on the platform consumer."
  value       = aws_iam_role.cf_reader.arn
}

output "dlq_url" {
  description = "Where unprocessable events accumulate. Alarm on its depth."
  value       = aws_sqs_queue.dlq.url
}

output "event_bus_name" {
  description = "Custom bus the gateway publishes to."
  value       = aws_cloudwatch_event_bus.snow.name
}
