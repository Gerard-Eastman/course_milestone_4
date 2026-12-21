"""Basic agent class. See https://mini-swe-agent.com/latest/advanced/control_flow/ for visual explanation
or https://minimal-agent.com for a tutorial on the basic building principles.
"""

import json
import logging
import time
import traceback
from pathlib import Path

from jinja2 import StrictUndefined, Template
from pydantic import BaseModel, field_validator

from minisweagent import Environment, Model, __version__
from minisweagent.checkpoint import wrap_checkpoints
from minisweagent.compress import Compactor
from minisweagent.exceptions import FormatError, InterruptAgentFlow, LimitsExceeded, TimeExceeded
from minisweagent.memory import wrap_memory
from minisweagent.utils.serialize import recursive_merge
from minisweagent.verify import wrap_environment


class AgentConfig(BaseModel):
    """Check the config files in minisweagent/config for example settings."""

    system_template: str
    """Template for the system message (the first message)."""
    instance_template: str
    """Template for the first user message specifying the task (the second message overall)."""
    step_limit: int = 0
    """Maximum number of steps the agent can take."""
    cost_limit: float = 3.0
    """Stop agent after exceeding (!) this cost."""
    wall_time_limit_seconds: int = 0
    """Stop agent after this many seconds of wall-clock time. 0 means no limit."""
    max_consecutive_format_errors: int = 25
    """Exit after this many format errors in a row (0 = no limit). Set high (25) so weak
    models (e.g. GPT 5.6 Luna) that repeatedly batch multiple command blocks get many
    chances to recover to a single valid action before the run is aborted."""
    output_path: Path | None = None
    """Save the trajectory to this path."""
    format_error_log_path: Path | None = None
    """Append each rejected (FormatError) model response here as JSONL, for bad-example
    mining and manual investigation. If None, defaults to <output_path dir>/format_errors.jsonl."""
    verify_mode: str = "off"
    """Verification-in-the-loop (see minisweagent/verify): "off", "observe" (the submit gate runs
    silently and is only logged) or "enforce" (failing submits are refused, regressions and one
    audit are reported, and each observation carries a time/cost line). Quote the value in yaml."""

    @field_validator("verify_mode", mode="before")
    @classmethod
    def _yaml_bool_to_mode(cls, value):
        """yaml reads an unquoted off/on as a boolean."""
        return {False: "off", True: "enforce"}.get(value, value) if isinstance(value, bool) else value

    enable_memory: bool = False
    """Requirement-ledger memory (see minisweagent/memory): the task's contract as numbered items the
    agent marks with the `mem` command, summarised after every command in a <memory> block."""
    memory_auto: bool = False
    """Memory v2 (needs enable_memory and the submit gate): after every harness check the ledger marks the
    sections whose probes passed as done and reopens the ones that failed, and lists what to build next."""
    gate_persist: bool = False
    """Milestone 4 (needs verify_mode "enforce"): the submit gate has no fixed number of refusals; it keeps
    refusing while the cost and time budget allow and the number of passing probes still reaches new bests."""
    security_checks: bool = False
    """Milestone 4 (needs the submit gate): the gate also runs the access-control probes (area "Access control")."""
    check_every_minutes: float = 0
    """Milestone 4 (needs verify_mode "enforce"): the harness tests the running cluster by itself every this many
    minutes and reports the failing probes (0: only the single audit of milestone 3). The results also update
    the memory's ledger when memory_auto is on."""
    rollback_retry: bool = False
    """Milestone 4 (needs enable_checkpoints and the gate with gate_persist): when a refused harness check passed
    clearly fewer probes than the best earlier one, the harness restores the best checked code at once and asks
    the agent to write down the cause and retry in a different way, instead of the run ending on the drop."""
    compress_context: bool = False
    """Milestone 4, improvement 4 (see minisweagent/compress): the model is sent a compacted conversation. Old
    command outputs are cut to their first and last lines, and only the newest copy of the <memory>, <checkpoint>
    and status blocks is kept. The saved trajectory keeps every message in full."""
    enable_checkpoints: bool = False
    """Checkpoints with rollback (see minisweagent/checkpoint): /app's source files are saved after every
    change, the agent can list/diff/restore them with the `ckpt` command, and with the submit gate on the
    best checked code is shipped if the final check is worse than an earlier one."""


class DefaultAgent:
    def __init__(self, model: Model, env: Environment, *, config_class: type = AgentConfig, **kwargs):
        """See the `AgentConfig` class for permitted keyword arguments."""
        self.config = config_class(**kwargs)
        self.messages: list[dict] = []
        self.model = model
        self.env = env
        self.extra_template_vars = {}
        self.logger = logging.getLogger("agent")
        self.cost = 0.0
        self.n_calls = 0
        self.n_consecutive_format_errors = 0
        self._start_time = time.time()
        self.compactor: Compactor | None = None
        if self.config.compress_context:
            out = self.config.output_path
            self.compactor = Compactor(log_dir=Path(out).parent if out else None)
        self.env = wrap_checkpoints(
            wrap_memory(wrap_environment(env, self, self.config.verify_mode), self, self.config.enable_memory),
            self,
            self.config.enable_checkpoints,
        )

    def get_template_vars(self, **kwargs) -> dict:
        return recursive_merge(
            self.config.model_dump(),
            self.env.get_template_vars(),
            self.model.get_template_vars(),
            {
                "n_model_calls": self.n_calls,
                "model_cost": self.cost,
                "elapsed_seconds": int(time.time() - self._start_time),
            },
            self.extra_template_vars,
            kwargs,
        )

    def _render_template(self, template: str) -> str:
        return Template(template, undefined=StrictUndefined).render(**self.get_template_vars())

    def add_messages(self, *messages: dict) -> list[dict]:
        self.logger.debug(messages)  # set log level to debug to see
        self.messages.extend(messages)
        return list(messages)

    def handle_uncaught_exception(self, e: Exception) -> list[dict]:
        return self.add_messages(
            self.model.format_message(
                role="exit",
                content=str(e),
                extra={
                    "exit_status": type(e).__name__,
                    "submission": "",
                    "exception_str": str(e),
                    "traceback": traceback.format_exc(),
                },
            )
        )

    def run(self, task: str = "", **kwargs) -> dict:
        """Run step() until agent is finished. Returns dictionary with exit_status, submission keys."""
        self.extra_template_vars |= {"task": task, **kwargs}
        self.messages = []
        self.add_messages(
            self.model.format_message(role="system", content=self._render_template(self.config.system_template)),
            self.model.format_message(role="user", content=self._render_template(self.config.instance_template)),
        )
        while True:
            try:
                self.step()
                self.n_consecutive_format_errors = 0  # reset on any clean step
            except FormatError as e:
                # The call was billed before parsing failed, so query() never got to charge it.
                self.cost += e.messages[0].get("extra", {}).get("cost", 0.0)
                self._log_format_error(e)  # persist the raw bad request for later inspection
                self.n_consecutive_format_errors += 1
                if 0 < self.config.max_consecutive_format_errors <= self.n_consecutive_format_errors:
                    self.add_messages(
                        *e.messages,
                        {
                            "role": "exit",
                            "content": "RepeatedFormatError",
                            "extra": {"exit_status": "RepeatedFormatError", "submission": ""},
                        },
                    )
                else:
                    self.add_messages(*e.messages)
            except InterruptAgentFlow as e:
                self.add_messages(*e.messages)
            except Exception as e:
                self.handle_uncaught_exception(e)
                raise
            finally:
                self.save(self.config.output_path)
            if self.messages[-1].get("role") == "exit":
                self._finish()
                break
        return self.messages[-1].get("extra", {})

    def _finish(self) -> None:
        """The run is over. If it did not end with an accepted submit (cost limit, time limit, format errors),
        give the harness one last turn: check the final /app and ship the best checked code (see verify, checkpoint)."""
        status = self.messages[-1].get("extra", {}).get("exit_status", "")
        hook = getattr(self.env, "finish", None)
        if status == "Submitted" or hook is None:
            return
        try:
            hook(status)
        except Exception as e:  # noqa: BLE001  fail open: the run is over either way
            self.logger.warning("finish hook failed: %r", e)
        self.save(self.config.output_path)

    def _context(self) -> list[dict]:
        """The messages sent to the model: all of them, or the compacted view (compress_context)."""
        if self.compactor is None:
            return self.messages
        try:
            return self.compactor.view(self.messages)
        except Exception as e:  # noqa: BLE001  fail open: send the full conversation
            self.logger.warning("context compaction failed: %r", e)
            return self.messages

    def _log_format_error(self, e: FormatError) -> None:
        # AIDEV-NOTE: persist each rejected model response (raw "bad request") for
        # bad-example mining and manual investigation -- it is otherwise dropped from
        # the saved trajectory. One JSON object per line: timestamp, step, n_actions, response.
        path = self.config.format_error_log_path
        if path is None:
            if self.config.output_path is None:
                return
            path = Path(self.config.output_path).parent / "format_errors.jsonl"
        extra = e.messages[0].get("extra", {}) if e.messages else {}
        record = {
            "timestamp": time.time(),
            "n_calls": self.n_calls,
            "n_actions": extra.get("n_actions"),
            "model_response": extra.get("model_response", ""),
        }
        try:
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a") as f:
                f.write(json.dumps(record) + "\n")
        except OSError:
            # Logging a bad request must never abort the run.
            self.logger.warning("Could not write format-error log to %s", path)

    def step(self) -> list[dict]:
        """Query the LM, execute actions."""
        return self.execute_actions(self.query())

    def query(self) -> dict:
        """Query the model and return model messages. Override to add hooks."""
        if 0 < self.config.step_limit <= self.n_calls or 0 < self.config.cost_limit <= self.cost:
            raise LimitsExceeded(
                {
                    "role": "exit",
                    "content": "LimitsExceeded",
                    "extra": {"exit_status": "LimitsExceeded", "submission": ""},
                }
            )
        if 0 < self.config.wall_time_limit_seconds <= int(time.time() - self._start_time):
            raise TimeExceeded(
                {
                    "role": "exit",
                    "content": "TimeExceeded",
                    "extra": {"exit_status": "TimeExceeded", "submission": ""},
                }
            )
        self.n_calls += 1
        message = self.model.query(self._context())
        self.cost += message.get("extra", {}).get("cost", 0.0)
        self.add_messages(message)
        return message

    def execute_actions(self, message: dict) -> list[dict]:
        """Execute actions in message, add observation messages, return them."""
        outputs = [self.env.execute(action) for action in message.get("extra", {}).get("actions", [])]
        return self.add_messages(*self.model.format_observation_messages(message, outputs, self.get_template_vars()))

    def serialize(self, *extra_dicts) -> dict:
        """Serialize agent state to a json-compatible nested dictionary for saving."""
        last_message = self.messages[-1] if self.messages else {}
        last_extra = last_message.get("extra", {})
        agent_data = {
            "info": {
                "model_stats": {
                    "instance_cost": self.cost,
                    "api_calls": self.n_calls,
                },
                "config": {
                    "agent": self.config.model_dump(mode="json"),
                    "agent_type": f"{self.__class__.__module__}.{self.__class__.__name__}",
                },
                "mini_version": __version__,
                "exit_status": last_extra.get("exit_status", ""),
                "submission": last_extra.get("submission", ""),
            },
            "messages": self.messages,
            "trajectory_format": "mini-swe-agent-1.1",
        }
        if self.compactor is not None:
            agent_data["info"]["compress"] = self.compactor.stats()
        return recursive_merge(agent_data, self.model.serialize(), self.env.serialize(), *extra_dicts)

    def save(self, path: Path | None, *extra_dicts) -> dict:
        """Save the trajectory of the agent to a file if path is given. Returns full serialized data.
        You can pass additional dictionaries with extra data to be (recursively) merged into the output data.
        """
        data = self.serialize(*extra_dicts)
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=2))
        return data
