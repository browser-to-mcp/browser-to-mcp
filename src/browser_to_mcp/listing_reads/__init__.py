"""Public reads reviewed with the engine. Changes invalidate affected drafts."""

from .contracts import Profile, Read, canonical

# First-party source at the pinned revision, src/experts/opportunities.js,
# requestJobs, fillStream and createJobEl. No user-controlled action or filters.
_REVISION = "19cd2b3e2a877943d57b8d46988f8ddebe11f698"
_MICRO1 = Profile(
    name="micro1-expert-roles-v1",
    page="https://www.micro1.ai/experts/opportunities",
    scripts=(
        (
            f"https://cdn.jsdelivr.net/gh/sahil-micro1/static-website@{_REVISION}/dist/experts/opportunities.min.js",
            "8b95d43e6e84d6e9cd19b87f68975d2948a074f7a10687c582d13dda35f4d838",
        ),
    ),
    requests=tuple(
        Read(
            f"https://prod-api.micro1.ai/api/v1/job/portal?page={page}&limit=18&keyword=",
            "fetch",
            canonical({"action": "get_all_jobs", "filters": {"type": ["EXPERT"]}}),
        )
        for page in range(1, 29)
    ),
    batch_size=18,
    records=("data",),
    title="job_name",
    title_selector=".jobs_name",
    total="total",
)
PROFILES = (_MICRO1,)


def lookup(page: str) -> Profile | None:
    return next((rule for rule in PROFILES if rule.page == page), None)


def matches(key: str, page: str) -> bool:
    profile = lookup(page)
    return bool(profile and profile.key == key)


def describe(key: str):
    return next(rule.summary() for rule in PROFILES if rule.key == key)


def start_session(key, page, factory, batches):
    from .session import ListingSession

    if not key:
        return None
    profile = lookup(page)
    if profile is None or profile.key != key:
        raise ValueError("Listing read profile changed. Rebuild and review this workflow.")
    return ListingSession(profile, factory, batches=batches)
