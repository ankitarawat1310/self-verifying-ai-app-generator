"""One bounded retry for a valid localized repair that makes no meaningful change."""
from . import localize


def retry_unchanged(client, req, resp, read, on_retry):
    # Invalid/protected edits must reach the existing rejection path, never be retried.
    if resp.check_permitted(req):
        return req, resp
    try:
        resolved = localize.apply_repair(read, resp.files, list(req.files))
    except localize.SpliceError:
        return req, resp
    def lines(src):
        return [line for line in src.splitlines() if line.strip()]
    if any(lines(src) != lines(read(path)) for path, src in resolved.items()):
        return req, resp
    feedback = ("RETRY FEEDBACK: Your previous response made no code change (or only changed blank lines). "
                "The failing test is still unresolved. Return an actual correction within the permitted functions. "
                "Use the read-only input schema to trace defaults and null values; preserve valid existing behavior.\n\n")
    failure = req.failure.model_copy(update={"log_excerpt": feedback + req.failure.log_excerpt[:6500]})
    retry = req.model_copy(update={"failure": failure})
    on_retry(retry, resp)
    return retry, client.repair(retry)
