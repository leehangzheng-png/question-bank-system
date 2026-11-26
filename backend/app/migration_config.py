"""One Alembic configuration for startup, health, restore and the CLI wrapper."""
from pathlib import Path
from alembic.config import Config


def alembic_config(ini_path: Path, database_url: str | None = None, *,
                   section: str = 'alembic', cmd_opts=None) -> Config:
    ini = ini_path.resolve(strict=True)
    config = Config(str(ini), ini_section=section, cmd_opts=cmd_opts)
    # Alembic 1.13 overwrites config_args['here'] with an unescaped directory.
    # Repair the actual ConfigParser defaults before any interpolation occurs.
    config.file_config.defaults()['here'] = str(ini.parent).replace('%', '%%')
    location = config.get_main_option('script_location')
    if location and not Path(location).is_absolute():
        location = str(ini.parent / location)
    if location:
        config.set_main_option('script_location', location.replace('%', '%%'))
    if database_url is not None:
        config.set_main_option('sqlalchemy.url', database_url.replace('%', '%%'))
    return config
