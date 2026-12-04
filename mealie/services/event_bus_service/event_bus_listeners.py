import json
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from typing import cast
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from fastapi.encoders import jsonable_encoder
from pydantic import UUID4
from sqlalchemy import and_, or_, select
from sqlalchemy.sql.elements import ColumnElement

from mealie.db.db_setup import session_context
from mealie.db.models.household.webhooks import GroupWebhooksModel
from mealie.repos.repository_factory import AllRepositories
from mealie.schema.household.group_events import GroupEventNotifierPrivate
from mealie.schema.household.webhook import WebhookOut

from .event_types import Event, EventDocumentType, EventTypes, EventWebhookData
from .publisher import ApprisePublisher, PublisherLike, WebhookPublisher


class EventListenerBase(ABC):
    def __init__(self, group_id: UUID4, household_id: UUID4, publisher: PublisherLike) -> None:
        self.group_id = group_id
        self.household_id = household_id
        self.publisher = publisher

    @abstractmethod
    def get_subscribers(self, event: Event) -> list:
        """Get a list of all subscribers to this event"""
        ...

    @abstractmethod
    def publish_to_subscribers(self, event: Event, subscribers: list) -> None:
        """Publishes the event to all subscribers"""
        ...


class AppriseEventListener(EventListenerBase):
    def __init__(self, group_id: UUID4, household_id: UUID4) -> None:
        super().__init__(group_id, household_id, ApprisePublisher())

    def get_subscribers(self, event: Event) -> list[str]:
        # The session (and its pool connection) lives only for this read unit.
        # The returned values are plain URL strings, so the blocking Apprise
        # delivery below runs with no database connection held.
        with session_context() as session:
            repos = AllRepositories(session, group_id=self.group_id, household_id=self.household_id)
            notifiers = cast(
                list[GroupEventNotifierPrivate],
                repos.group_event_notifier.multi_query({"enabled": True}, override_schema=GroupEventNotifierPrivate),
            )

            urls = [notifier.apprise_url for notifier in notifiers if getattr(notifier.options, event.event_type.name)]
            return AppriseEventListener.update_urls_with_event_data(urls, event)

    def publish_to_subscribers(self, event: Event, subscribers: list[str]) -> None:
        self.publisher.publish(event, subscribers)

    @staticmethod
    def update_urls_with_event_data(urls: list[str], event: Event):
        params = {
            "event_type": event.event_type.name,
            "integration_id": event.integration_id,
            "document_data": json.dumps(jsonable_encoder(event.document_data)),
            "event_id": str(event.event_id),
            "timestamp": event.timestamp.isoformat() if event.timestamp else None,
        }

        return [
            # We use query params to add custom key: value pairs to the Apprise payload by prepending the key with ":".
            (
                AppriseEventListener.merge_query_parameters(url, {f":{k}": v for k, v in params.items()})
                # only certain endpoints support the custom key: value pairs, so we only apply them to those endpoints
                if AppriseEventListener.is_custom_url(url)
                else url
            )
            for url in urls
        ]

    @staticmethod
    def merge_query_parameters(url: str, params: dict):
        scheme, netloc, path, query_string, fragment = urlsplit(url)

        # merge query params
        query_params = parse_qs(query_string)
        query_params.update(params)
        new_query_string = urlencode(query_params, doseq=True)

        return urlunsplit((scheme, netloc, path, new_query_string, fragment))

    @staticmethod
    def is_custom_url(url: str):
        return url.split(":", 1)[0].lower() in [
            "form",
            "forms",
            "json",
            "jsons",
            "xml",
            "xmls",
        ]


class WebhookEventListener(EventListenerBase):
    def __init__(self, group_id: UUID4, household_id: UUID4) -> None:
        super().__init__(group_id, household_id, WebhookPublisher())

    def get_subscribers(self, event: Event) -> list[WebhookOut]:
        # we only care about events that contain webhook information
        if not (event.event_type == EventTypes.webhook_task and isinstance(event.document_data, EventWebhookData)):
            return []

        return self.get_scheduled_webhooks(event.document_data.webhook_start_dt, event.document_data.webhook_end_dt)

    def publish_to_subscribers(self, event: Event, subscribers: list[WebhookOut]) -> None:
        if not isinstance(event.document_data, EventWebhookData):
            return

        # Resolve every database-backed payload inside a short-lived session.
        # The block closes (returning the pooled connection) before the
        # blocking HTTP delivery below, so a slow/unreachable webhook endpoint
        # can no longer pin a PostgreSQL connection for the whole send.
        match event.document_data.document_type:
            case EventDocumentType.mealplan:
                with session_context() as session:
                    meal_repo = AllRepositories(session, group_id=self.group_id, household_id=self.household_id).meals
                    meal_data = meal_repo.get_meals_by_date_range(
                        event.document_data.webhook_start_dt, event.document_data.webhook_end_dt
                    )
                event.document_data.webhook_body = meal_data or None
            case _:
                if event.event_type is EventTypes.test_message:
                    # make sure the webhook has a valid body so it gets sent
                    event.document_data.webhook_body = event.document_data.webhook_body or []

        # Only publish to subscribers if we have a webhook body to send. This
        # runs with no session/transaction open.
        if event.document_data.webhook_body is not None:
            self.publisher.publish(event, [webhook.url for webhook in subscribers])

    def get_scheduled_webhooks(self, start_dt: datetime, end_dt: datetime) -> list[WebhookOut]:
        """Fetches all scheduled webhooks from the database as detached schemas"""
        start_time = start_dt.astimezone(UTC).time()
        end_time = end_dt.astimezone(UTC).time()

        # Webhooks store a time of day, not a datetime, so we compare against the window's time of day.
        # This means the window can wrap around midnight UTC, which inverts the comparison.
        time_filter: ColumnElement[bool]
        if start_time <= end_time:
            time_filter = and_(
                GroupWebhooksModel.scheduled_time > start_time,
                GroupWebhooksModel.scheduled_time <= end_time,
            )
        else:
            # the window spans midnight UTC
            time_filter = or_(
                GroupWebhooksModel.scheduled_time > start_time,
                GroupWebhooksModel.scheduled_time <= end_time,
            )

        with session_context() as session:
            stmt = select(GroupWebhooksModel).where(
                GroupWebhooksModel.enabled == True,  # noqa: E712 - required for SQLAlchemy comparison
                time_filter,
                GroupWebhooksModel.group_id == self.group_id,
                GroupWebhooksModel.household_id == self.household_id,
            )
            rows = session.execute(stmt).scalars().all()
            return [WebhookOut.model_validate(row) for row in rows]
