"""Print a new guest access code (valid for 7 days, or the number of days given).

Run on the host:  docker compose exec shelf python scripts/guest_code.py [days]
A friend enters it on the Shelf start page and gets an empty shelf for 24 hours.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main  # noqa: E402

days = int(sys.argv[1]) if len(sys.argv) > 1 else main.GUEST_CODE_DAYS
print(main.create_guest_code(days))
