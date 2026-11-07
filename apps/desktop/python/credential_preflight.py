"""Credential stdin transport check. Standard library only; never imports the updater."""

import json
import re
import sys


def main(argv=None):
    if (sys.argv[1:] if argv is None else argv):
        state = "CREDENTIAL_WORKER_FAILED"
    else:
        try:
            value = sys.stdin.buffer.read(513).decode("utf-8")
            if not value:
                state = "CONFIG_NOT_FOUND"
            elif re.fullmatch(r"[a-zA-Z0-9]{16,256}", value):
                state = "CREDENTIAL_OK"
            else:
                state = "CREDENTIAL_FORMAT_INVALID"
            value = ""
        except UnicodeError:
            state = "CREDENTIAL_FORMAT_INVALID"
        except (OSError, ValueError):
            state = "CREDENTIAL_READ_FAILED"
    print(json.dumps({"result": {"state": state}}), flush=True)


if __name__ == "__main__":
    main()
