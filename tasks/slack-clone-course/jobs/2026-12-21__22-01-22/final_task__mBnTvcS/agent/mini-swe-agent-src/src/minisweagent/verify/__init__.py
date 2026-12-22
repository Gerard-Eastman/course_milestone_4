"""Verification-in-the-loop for mini-swe-agent. See `env.py` for what it does."""

VERIFY_MODES = ("off", "observe", "enforce")


def wrap_environment(env, agent, mode: str):
    """Wrap `env` with the harness checks unless `mode` is "off"."""
    if mode not in VERIFY_MODES:
        raise ValueError(f"verify_mode must be one of {VERIFY_MODES}, got {mode!r}")
    if mode == "off":
        return env
    from minisweagent.verify.env import VerifyingEnvironment

    return VerifyingEnvironment(env, agent, mode)
