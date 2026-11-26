"""Run Alembic from any workdir, including application roots containing %."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from alembic.config import CommandLine
from app.migration_config import alembic_config


def main(argv=None):
    cli = CommandLine(prog='python tools/migrate.py')
    options = cli.parser.parse_args(argv)
    if not hasattr(options, 'cmd'):
        cli.parser.error('too few arguments')
    if options.config != 'alembic.ini':
        cli.parser.error('此入口固定使用所属 backend/alembic.ini，不接受其他 -c 配置')
    config = alembic_config(ROOT/'alembic.ini', section=options.name, cmd_opts=options)
    cli.run_cmd(config, options)


if __name__ == '__main__':
    main()
