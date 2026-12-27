"""A duplex scan has a sheet limit, or ends when the feeder is empty.

The historical wire/record mode "ScanTwenty" identifies physical acquisition.
For records written before sheet selection was introduced it implies 20 sheets.
"""
DEFAULT_SHEETS = 20
MAX_SHEETS = 500
MAX_FACES = 2 * MAX_SHEETS


def validate_sheets(sheets):
    if sheets is not None and (type(sheets) is not int or not 1 <= sheets <= MAX_SHEETS):
        raise ValueError("Invalid sheet count")
    return sheets


def target_faces(sheets):
    return None if validate_sheets(sheets) is None else sheets * 2


def plan_from(record):
    if not isinstance(record, dict):
        raise ValueError("Invalid scan plan")
    return validate_sheets(record.get("sheets", DEFAULT_SHEETS))


def checked_total(run):
    """Use the sealed plan, never a shorter list of existing files, to approve a run."""
    target = target_faces(plan_from(run))
    total = run.get("total_faces", target)
    if (not run or "sheets" in run and "total_faces" not in run
            or type(total) is not int or not 2 <= total <= MAX_FACES or total % 2
            or target is not None and total != target
            or target is None and (not isinstance(run.get("source"), dict)
                                   or run["source"].get("feeder_empty") is not True)):
        raise ValueError("Unconfirmed sheet count")
    return total
