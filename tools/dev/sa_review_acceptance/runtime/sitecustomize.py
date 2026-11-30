"""Apply isolation guards before normal App and collector imports."""

import os

if os.environ.get("SA_ACCEPTANCE_SESSION") and os.environ.get("SA_ACCEPTANCE_PROCESS_KIND") != "snapshot":
    try:
        from tools.dev.sa_review_acceptance.runtime.guard import install
        install()
    except BaseException:
        # Python otherwise reports a sitecustomize error and continues unguarded.
        os.write(2, b"acceptance_runtime_guard_failed\n")
        os._exit(78)
