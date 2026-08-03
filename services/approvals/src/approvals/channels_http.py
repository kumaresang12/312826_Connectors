"""HTTP-based approval channel adapters (Teams, Slack).

Both are optional. ``import approvals.channels_http`` stays cheap; the
``httpx`` dependency is only imported inside the adapter constructor,
so operators who never enable a wire channel don't pay for it.

Teams
-----

We hit the incoming-webhook URL directly. That is deliberately simpler
than MS Graph's Bot Framework: incoming webhooks accept an Adaptive
Card payload with zero delegated-auth ceremony, and every enterprise
tenant already has the shape figured out. The trade-off is that
button-click interactions round-trip through a separate action URL
that the operator wires to ``POST /v1/approvals/{id}/decision``; the
service does not need to expose an Outgoing-Webhook endpoint.

Slack
-----

Slack Block Kit via ``chat.postMessage``. Uses a bot token in the
``Authorization: Bearer`` header. Interactive-message decisions
similarly land on ``/v1/approvals/{id}/decision`` via the operator's
own Slack app configuration.
"""

from __future__ import annotations

from typing import Any

from cf_approvals import ApprovalChannel, ApprovalRequest, DeliveryReceipt


def _adaptive_card(request: ApprovalRequest, *, decision_url: str) -> dict[str, Any]:
    """Render a minimal Adaptive Card describing ``request``.

    Includes the SoD tags verbatim -- the approver sees what the
    policy plane saw. Two ``Action.Http`` buttons post the decision
    back to the service; the operator fills in ``decision_url`` with a
    tenant-visible URL for ``/v1/approvals/{id}/decision``.
    """
    sod = ", ".join(request.sod_tags_evaluated) if request.sod_tags_evaluated else "-"
    return {
        "type": "message",
        "attachments": [
            {
                "contentType": "application/vnd.microsoft.card.adaptive",
                "content": {
                    "type": "AdaptiveCard",
                    "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                    "version": "1.4",
                    "body": [
                        {
                            "type": "TextBlock",
                            "size": "Medium",
                            "weight": "Bolder",
                            "text": f"Approval required: {request.capability}",
                        },
                        {
                            "type": "FactSet",
                            "facts": [
                                {"title": "Tenant", "value": request.tenant},
                                {"title": "Connector", "value": request.connector},
                                {"title": "Gate", "value": request.gate},
                                {"title": "Requester", "value": request.requester_subject},
                                {"title": "SoD tags", "value": sod},
                                {"title": "Expires", "value": request.expires_at.isoformat()},
                            ],
                        },
                    ],
                    "actions": [
                        {
                            "type": "Action.Http",
                            "title": "Approve",
                            "method": "POST",
                            "url": decision_url,
                            "body": (
                                '{"outcome":"granted","approver_subject":"${userPrincipalName}"}'
                            ),
                            "headers": [
                                {"name": "Content-Type", "value": "application/json"},
                            ],
                        },
                        {
                            "type": "Action.Http",
                            "title": "Deny",
                            "method": "POST",
                            "url": decision_url,
                            "body": (
                                '{"outcome":"denied","approver_subject":"${userPrincipalName}"}'
                            ),
                            "headers": [
                                {"name": "Content-Type", "value": "application/json"},
                            ],
                        },
                    ],
                },
            }
        ],
    }


def _slack_blocks(request: ApprovalRequest) -> dict[str, Any]:
    """Slack Block Kit rendering."""
    sod = ", ".join(request.sod_tags_evaluated) if request.sod_tags_evaluated else "-"
    return {
        "text": f"Approval required: {request.capability}",
        "blocks": [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": f"Approval: {request.capability}"},
            },
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*Tenant*\n{request.tenant}"},
                    {"type": "mrkdwn", "text": f"*Connector*\n{request.connector}"},
                    {"type": "mrkdwn", "text": f"*Gate*\n{request.gate}"},
                    {"type": "mrkdwn", "text": f"*Requester*\n{request.requester_subject}"},
                    {"type": "mrkdwn", "text": f"*SoD tags*\n{sod}"},
                    {"type": "mrkdwn", "text": f"*Expires*\n{request.expires_at.isoformat()}"},
                ],
            },
            {
                "type": "actions",
                "block_id": f"approval:{request.request_id}",
                "elements": [
                    {
                        "type": "button",
                        "action_id": "approve",
                        "style": "primary",
                        "text": {"type": "plain_text", "text": "Approve"},
                        "value": request.request_id,
                    },
                    {
                        "type": "button",
                        "action_id": "deny",
                        "style": "danger",
                        "text": {"type": "plain_text", "text": "Deny"},
                        "value": request.request_id,
                    },
                ],
            },
        ],
    }


class TeamsApprovalChannel:
    """Posts an Adaptive Card to a Teams incoming-webhook URL.

    The httpx client is constructed lazily so importing this module
    never requires the ``[teams]`` extra to be installed; only calls
    to :meth:`deliver` need it.
    """

    __slots__ = ("_client", "_decision_url", "_webhook_url")

    name = "teams"

    def __init__(
        self,
        *,
        webhook_url: str,
        decision_url: str,
        client: Any | None = None,
    ) -> None:
        if not webhook_url:
            raise ValueError("webhook_url is required")
        if not decision_url:
            raise ValueError("decision_url is required")
        self._webhook_url = webhook_url
        self._decision_url = decision_url
        self._client = client  # injectable for tests

    async def deliver(self, request: ApprovalRequest) -> DeliveryReceipt:
        client = self._client
        if client is None:
            import httpx  # local import so the [teams] extra stays optional

            client = httpx.AsyncClient(timeout=10.0)
            close_after = True
        else:
            close_after = False
        try:
            response = await client.post(
                self._webhook_url,
                json=_adaptive_card(request, decision_url=self._decision_url),
            )
        except Exception as exc:  # network failure is a delivery failure
            return DeliveryReceipt(channel=self.name, delivered=False, detail=str(exc))
        finally:
            if close_after:
                await client.aclose()
        if response.status_code >= 400:
            return DeliveryReceipt(
                channel=self.name,
                delivered=False,
                detail=f"HTTP {response.status_code}",
            )
        return DeliveryReceipt(channel=self.name, delivered=True)


class SlackApprovalChannel:
    """Posts a Block Kit message via ``chat.postMessage``.

    ``token`` is a bot token; ``channel`` is the target channel id.
    ``client`` is injectable for tests.
    """

    __slots__ = ("_channel", "_client", "_endpoint", "_token")

    name = "slack"

    def __init__(
        self,
        *,
        token: str,
        channel: str,
        endpoint: str = "https://slack.com/api/chat.postMessage",
        client: Any | None = None,
    ) -> None:
        if not token:
            raise ValueError("token is required")
        if not channel:
            raise ValueError("channel is required")
        self._token = token
        self._channel = channel
        self._endpoint = endpoint
        self._client = client

    async def deliver(self, request: ApprovalRequest) -> DeliveryReceipt:
        client = self._client
        if client is None:
            import httpx  # local import so the [slack] extra stays optional

            client = httpx.AsyncClient(timeout=10.0)
            close_after = True
        else:
            close_after = False
        body = {"channel": self._channel, **_slack_blocks(request)}
        try:
            response = await client.post(
                self._endpoint,
                json=body,
                headers={
                    "Authorization": f"Bearer {self._token}",
                    "Content-Type": "application/json; charset=utf-8",
                },
            )
        except Exception as exc:
            return DeliveryReceipt(channel=self.name, delivered=False, detail=str(exc))
        finally:
            if close_after:
                await client.aclose()
        if response.status_code >= 400:
            return DeliveryReceipt(
                channel=self.name,
                delivered=False,
                detail=f"HTTP {response.status_code}",
            )
        # Slack always returns 200 on protocol errors and encodes the
        # real status in ``ok``. Handle that so a bad token doesn't
        # silently look like a success.
        try:
            data = response.json()
        except Exception:  # noqa: BLE001
            data = {}
        if isinstance(data, dict) and data.get("ok") is False:
            return DeliveryReceipt(
                channel=self.name,
                delivered=False,
                detail=str(data.get("error", "slack_error")),
            )
        return DeliveryReceipt(channel=self.name, delivered=True)


__all__ = [
    "SlackApprovalChannel",
    "TeamsApprovalChannel",
]
