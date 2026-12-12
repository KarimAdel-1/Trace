"""Allow ``python -m trace_qnx ...`` as an alias for the ``trace`` console script."""

import sys

from trace_qnx.cli import main

if __name__ == "__main__":
    sys.exit(main())
