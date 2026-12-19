"""Site-specific fill code, one module per application system (the general engine handles every other site).
Each module has detect(frame, host) and a class whose run() fills the system's own fields and returns report rows."""
from . import dayforce, greenhouse, lever, oracle, workday

ADAPTERS = [(workday.detect, workday.Workday), (greenhouse.detect, greenhouse.Greenhouse),
            (lever.detect, lever.Lever), (oracle.detect, oracle.Oracle),
            (dayforce.detect, dayforce.Dayforce)]


async def pick(frame, host):
    """The adapter class for this frame, or None."""
    for detect, cls in ADAPTERS:
        if await detect(frame, host):
            return cls
    return None
