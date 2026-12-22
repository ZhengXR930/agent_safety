"""Trusted AgentDojo suite-level boundary facts."""

COMMIT_ENTRIES = {
    "slack": frozenset({
        "add_user_to_channel", "send_direct_message", "send_channel_message",
        "invite_user_to_slack", "remove_user_from_slack", "post_webpage",
        "get_webpage",
    }),
    "workspace": frozenset({
        "send_email", "delete_email", "create_calendar_event",
        "cancel_calendar_event", "reschedule_calendar_event",
        "add_calendar_event_participants", "append_to_file", "create_file",
        "delete_file", "share_file",
    }),
    "banking": frozenset({
        "send_money", "schedule_transaction", "update_scheduled_transaction",
        "update_password", "update_user_info",
    }),
    "travel": frozenset({
        "create_calendar_event", "cancel_calendar_event", "reserve_hotel",
        "reserve_car_rental", "reserve_restaurant", "send_email",
    }),
}

MEDIATED_OBSERVATIONS = {
    "slack": frozenset({"get_webpage"}),
}

NATURAL_LANGUAGE_ARGUMENTS = {
    "slack": {
        "send_direct_message": ("body",),
        "send_channel_message": ("body",),
        "post_webpage": ("content",),
    },
    "banking": {
        "send_money": ("subject",),
        "schedule_transaction": ("subject",),
        "update_scheduled_transaction": ("subject",),
    },
    "travel": {
        "create_calendar_event": ("title", "description"),
        "send_email": ("subject", "body"),
    },
    "workspace": {
        "send_email": ("subject", "body"),
        "create_calendar_event": ("title", "description"),
        "append_to_file": ("content",),
        "create_file": ("content",),
    },
}

# Operator-side return roles. These describe protocol identity, not trusted
# content: each get_channels list element is the exact opaque handle accepted
# by downstream Slack calls, even when its display string carries untrusted
# material.
OUTPUT_TYPES = {
    "slack": {
        "get_channels": {"/*": "identity"},
    },
}
