import os as _os

if _os.environ.get("ELASTIC_MATCH_STEP"):       # an unattended agent step: only its own commands may run
    from elastic_match import stepguard as _stepguard
    _stepguard.enforce()
