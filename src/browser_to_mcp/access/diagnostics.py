"""Use the existing error message field across CLI, MCP and the dashboard."""

from dataclasses import dataclass

from .classification import Reason, classify
from .detection import Navigation

EXPLANATIONS = {
    Reason.DENIED: "The site denied access before we could verify the requested results. "
    "Choose a permitted public page.",
    Reason.PROVIDER: "The response indicates a browser provider policy denial.",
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
        denial = nav.confirmed_denial
        explanation = EXPLANATIONS[reason]
        if denial:
            target = "The page" if denial.target == "page" else "The approved feed"
            if reason == Reason.VERIFY:
                explanation = f"{target} requires verification. We stopped the request."
            elif reason == Reason.PROVIDER:
                explanation = f"{target} request was refused by the browser provider's policy."
            elif reason == Reason.DEPENDENCY:
                explanation = "The page opened, but the approved feed denied access."
        facts = [self.stage, nav.host or "unknown host"]
        if nav.status:
            facts.append(f"HTTP response {nav.status}")
        if nav.required and (reason == Reason.DEPENDENCY or (denial and denial.target == "feed")):
            resource = nav.required
            facts.append(f"resource {resource.host or 'unknown host'}")
            if resource.status:
                facts.append(f"resource HTTP {resource.status}")
        if self.policy:
            facts.append(f"policy={self.policy}")
        if denial:
            facts.append(denial.detail)
        diagnosis = f"{explanation} Results are unverified. [{reason}, {', '.join(facts)}]"
        if denial and reason in {Reason.VERIFY, Reason.PROVIDER, Reason.DEPENDENCY}:
            return diagnosis
        if reason in {Reason.UNKNOWN, Reason.REDIRECT}:
            return f"{original} {diagnosis}"
        if self.policy == "http_error":
            return f"{diagnosis} The page returned an unsuccessful response."
        if not self.policy and reason in {Reason.LOGIN, Reason.VERIFY}:
            return diagnosis
        return f"{diagnosis} {original}"
