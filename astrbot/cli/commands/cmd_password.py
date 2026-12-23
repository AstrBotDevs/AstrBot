import click

from .cmd_conf import (
    _resolve_cli_config_path,
    _set_dashboard_password,
    _set_nested_item,
    _update_config,
    _validate_dashboard_password,
    _validate_dashboard_username,
)


@click.command(name="password")
@click.option(
    "--username",
    help="Optional dashboard username to set together with the new password.",
)
def password(username: str | None) -> None:
    """Change the AstrBot dashboard password."""
    _resolve_cli_config_path()
    validated_username = (
        _validate_dashboard_username(username.strip()) if username is not None else None
    )

    new_password = click.prompt(
        "New dashboard password",
        hide_input=True,
        confirmation_prompt=True,
    )
    validated_password = _validate_dashboard_password(new_password)

    def _apply(config: dict) -> None:
        if validated_username is not None:
            _set_nested_item(config, "dashboard.username", validated_username)
        _set_dashboard_password(config, validated_password)

    _update_config(_apply)

    click.echo("Dashboard password updated.")
    if validated_username is not None:
        click.echo(f"Dashboard username updated: {validated_username}")
