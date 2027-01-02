import click

from astrbot.manage import update_password

from ..utils import check_astrbot_root, get_astrbot_root


def update_legacy_password(
    *, username: str | None = None, new_password: str | None = None
) -> None:
    """Select the current Python CLI workspace before offline recovery.

    Args:
        username: Optional WebUI username to set at the same time.
        new_password: Existing conf argument, otherwise prompt interactively.
    """
    root = get_astrbot_root()
    if not check_astrbot_root(root):
        raise click.ClickException(
            f"{root} is not a valid AstrBot root directory. Use 'astrbot init' to initialize",
        )
    update_password(root, username=username, new_password=new_password, legacy=True)


@click.command(name="password")
@click.option(
    "--username",
    help="Optional dashboard username to set together with the new password.",
)
def password(username: str | None) -> None:
    """Change the AstrBot dashboard password."""
    update_legacy_password(username=username)
    click.echo("Dashboard password updated.")
    if username is not None:
        click.echo(f"Dashboard username updated: {username.strip()}")
