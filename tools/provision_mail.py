"""Private, one-time machine provisioning. Never writes a key into source or releases."""
import argparse
import getpass
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autotik.security import SecretBox, seal_machine, protect_file

parser = argparse.ArgumentParser()
parser.add_argument("--data-dir", action="append", required=True)
parser.add_argument("--windows-user", help="Windows account that will run the application (machine-protected bootstrap)")
args = parser.parse_args()
key = getpass.getpass("API key (hidden): ").strip()
if not key:
    raise SystemExit("Key is empty")
for directory in args.data_dir:
    path = Path(directory).resolve()
    path.mkdir(parents=True, exist_ok=True)
    temporary = path / "mail-bootstrap.tmp"
    encoded = seal_machine(key) if args.windows_user else SecretBox(path).seal(key)
    temporary.write_text(encoded, encoding="ascii")
    protect_file(temporary, args.windows_user)
    temporary.replace(path / ("mail-bootstrap-machine.enc" if args.windows_user else "mail-bootstrap.enc"))
print("MAIL_KEY_SAVED_ENCRYPTED")
