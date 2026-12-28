"""Use the existing error message field across CLI, MCP and the dashboard."""

from dataclasses import dataclass

from .classification import Reason, classify
from .detection import Navigation

EXPLANATIONS = {
    Reason.DENIED: "The site denied access before we could verify the requested results. "
    "Choose a permitted public page.",
    Reason.LOGIN: "The site requires sign-in. Choose a page available without an account.",
    Reason.LIMITED: "The site limited requests. Wait before making a new request.",
    Reason.VERIFY: "The site requires verification. We stopped at that step. "
    "Choose a public page that does not require verification.",
    Reason.DEPENDENCY: "A required listing resource was blocked or failed validation. "
    "Review the approved script or data request.",
    Reason.REDIRECT: "The site requested a redirect. Review the final public URL.",
    Reason.UNKNOWN: "There is not enough evidence to confirm an access restriction. "
    "Check page availability and the browser policy.",
}


@dataclass(frozen=True, slots=True)
class Diagnostic:
    navigation: Navigation
    stage: str
    policy: str | None

    def explain(self, original: str) -> str:
        nav = self.navigation
        reason = classify(nav, self.policy)
        if nav.authorization_preflight and reason in (None, Reason.UNKNOWN):
            original += (
                " A separate data request asked to send an Authorization header."
                " We blocked its permission check locally. The server's requirements are unknown."
            )
        if reason is None:
            return original
        facts = [self.stage, nav.host or "unknown host"]
        if nav.status:
            facts.append(f"HTTP response {nav.status}")
        if nav.required and reason == Reason.DEPENDENCY:
            resource = nav.required
            facts.append(f"resource {resource.host or 'unknown host'}")
            if resource.status:
                facts.append(f"resource HTTP {resource.status}")
        if self.policy:
            facts.append(f"policy={self.policy}")
        if nav.denial_detail and (
            reason == Reason.DENIED
            or (reason == Reason.DEPENDENCY and nav.required and nav.required.status == 403)
        ):
            facts.append(nav.denial_detail)
        diagnosis = f"{EXPLANATIONS[reason]} Results are unverified. [{reason}, {', '.join(facts)}]"
        if reason in {Reason.UNKNOWN, Reason.REDIRECT}:
            return f"{original} {diagnosis}"
        if self.policy == "http_error":
            return f"{diagnosis} The page returned an unsuccessful response."
        if not self.policy and reason in {Reason.LOGIN, Reason.VERIFY}:
            return diagnosis
        return f"{diagnosis} {original}"
