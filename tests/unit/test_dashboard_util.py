"""Tests for dashboard route utility helpers."""

import pytest

from astrbot.core.config.default import CONFIG_METADATA_2
from astrbot.dashboard.services.config_service import get_schema_item, validate_config


def test_get_schema_item_template_list_file_item():
    schema = {
        "demo_templates": {
            "type": "template_list",
            "templates": {
                "api_provider": {
                    "items": {
                        "tls_certificate_files": {"type": "file"},
                    },
                },
            },
        },
    }

    meta = get_schema_item(
        schema,
        "demo_templates.templates.api_provider.tls_certificate_files",
    )

    assert meta == {"type": "file"}


def test_get_schema_item_nested_template_list_file_item():
    schema = {
        "group": {
            "type": "object",
            "items": {
                "demo_templates": {
                    "type": "template_list",
                    "templates": {
                        "nested_profile": {
                            "items": {
                                "profile": {
                                    "type": "object",
                                    "items": {
                                        "attachments": {"type": "file"},
                                    },
                                },
                            },
                        },
                    },
                },
            },
        },
    }

    meta = get_schema_item(
        schema,
        "group.demo_templates.templates.nested_profile.profile.attachments",
    )

    assert meta == {"type": "file"}


def test_validate_config_template_list_file_path_uses_template_schema_path():
    schema = {
        "demo_templates": {
            "type": "template_list",
            "templates": {
                "api_provider": {
                    "items": {
                        "tls_certificate_files": {"type": "file"},
                    },
                },
            },
        },
    }
    data = {
        "demo_templates": [
            {
                "__template_key": "api_provider",
                "tls_certificate_files": [
                    "files/demo_templates/templates/api_provider/tls_certificate_files/cert.pem"
                ],
            }
        ]
    }

    errors, validated = validate_config(data, schema, is_core=False)

    assert errors == []
    assert validated == data


def test_validate_config_normalizes_dashboard_trusted_proxies():
    """Valid dashboard proxy settings pass and are trimmed."""
    data = {
        "dashboard": {
            "trust_proxy_headers": True,
            "trusted_proxies": [" 127.0.0.1/32 ", "172.17.0.1", "2001:db8::/32"],
        }
    }

    errors, validated = validate_config(data, CONFIG_METADATA_2, is_core=True)

    assert errors == []
    assert validated["dashboard"]["trusted_proxies"] == [
        "127.0.0.1/32",
        "172.17.0.1",
        "2001:db8::/32",
    ]


@pytest.mark.parametrize(
    ("dashboard", "expected_error"),
    [
        ({"trust_proxy_headers": "true"}, "must be a boolean"),
        ({"trust_proxy_headers": 1}, "must be a boolean"),
        ({"trusted_proxies": "127.0.0.1/32"}, "must be a list"),
        ({"trusted_proxies": [123]}, "must be a non-empty string"),
        ({"trusted_proxies": [""]}, "must be a non-empty string"),
        (
            {"trusted_proxies": ["not-an-ip"]},
            "not a valid IP address or CIDR range",
        ),
        (
            {"trusted_proxies": ["10.0.0.0/33"]},
            "not a valid IP address or CIDR range",
        ),
    ],
)
def test_validate_config_rejects_invalid_dashboard_proxy_settings(
    dashboard, expected_error
):
    """Malformed trust settings must be rejected before they are persisted."""
    errors, _ = validate_config(
        {"dashboard": dashboard}, CONFIG_METADATA_2, is_core=True
    )

    assert any(expected_error in error for error in errors), errors
