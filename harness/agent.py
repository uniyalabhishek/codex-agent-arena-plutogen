"""The ReAct code-agent loop — our owned core.

Each turn: the model writes ONE python block, the env executes it, and the
stdout/traceback comes back as the next observation. State persists in the
env's IPython shell across turns. We stop when the task calls complete_task.

The loop is content-agnostic: it appends whatever `system_addendum` it is given
(API catalog, self-verify rules, demos) without knowing what's in it. That keeps
the model boundary (model.py) and the prompt boundary (run.py) cleanly separate.
"""
from __future__ import annotations

import json
import os
import re

from harness.strategies import strategy_code

# Prefer a complete ```python ... ``` block; fall back to a partial/open one.
_FULL_CODE = re.compile(r"```(?:python)?\s*\n(.*?)```", re.S)
_PARTIAL_CODE = re.compile(r"```(?:python)?\s*\n(.*)", re.S)


def find_code_block(text: str) -> str | None:
    """Return the python code from a reply, or None if there is no code block.

    Returning None (rather than the raw prose) lets the loop *nudge* the model
    instead of executing English as Python — a common failure when the model
    narrates without emitting a block.
    """
    m = _FULL_CODE.search(text)
    if m:
        return m.group(1).strip()
    m = _PARTIAL_CODE.search(text)
    if m:
        return m.group(1).strip()
    return None


def _render_preamble(preamble: str, world) -> str:
    """Fill the react-instructions placeholders for this task."""
    s = world.task.supervisor
    app_descriptions = json.dumps(world.task.app_descriptions, indent=1)
    return (
        preamble
        .replace("{{ main_user.first_name }}", str(s.first_name))
        .replace("{{ main_user.last_name }}", str(s.last_name))
        .replace("{{ main_user.email }}", str(s.email))
        .replace("{{ main_user.phone_number }}", str(s.phone_number))
        .replace("{{ app_descriptions }}", app_descriptions)
    )


_NO_CODE_NUDGE = (
    "I don't see a python code block in your last message. Respond with exactly ONE "
    "```python ... ``` block that makes progress on the task, or that calls "
    "apis.supervisor.complete_task(...) if you are done."
)

_COMPLETE_TASK_RE = re.compile(r"apis\.supervisor\.complete_task\s*\(")
_ANSWER_NONE_RE = re.compile(r"complete_task\s*\(\s*(?:answer\s*=\s*)?(?:None|null)?\s*\)")
_FAIL_RE = re.compile(r"complete_task\s*\([^)]*status\s*=\s*['\"]fail['\"]")
_MUTATING_API_RE = re.compile(
    r"apis\.(?!api_docs|supervisor)\w+\.\w*"
    r"(add|archive|buy|cancel|create|delete|disable|enable|insert|move|order|"
    r"pay|place|purchase|remove|request|schedule|send|set|start|stop|update|write)"
    r"\w*\s*\(",
    re.I,
)
_READBACK_RE = re.compile(
    r"(assert\s+|apis\.(?!api_docs|supervisor)\w+\.\w*"
    r"(find|get|list|read|search|show)\w*\s*\()",
    re.I,
)


def _completion_guard(code: str, traits: dict, mutation_seen: bool, verified_after_mutation: bool) -> str | None:
    """Return a nudge if a proposed complete_task call is premature.

    This is a generic safety valve for weak models. It does not inspect task IDs
    or expected answers; it only enforces the AppWorld contract implied by the
    instruction.
    """
    if not _COMPLETE_TASK_RE.search(code):
        return None
    if _FAIL_RE.search(code):
        return (
            "Do not exit with status='fail' yet. The AppWorld tasks are intended "
            "to be solvable. Inspect the relevant API docs/data, choose a concrete "
            "next action, and continue with exactly one python code block."
        )
    if traits.get("needs_answer") and _ANSWER_NONE_RE.search(code):
        return (
            "This is an answer task, but your complete_task call has no concrete "
            "answer. Compute the minimal requested value first, print it, and then "
            "call apis.supervisor.complete_task(answer=value)."
        )
    if traits.get("mutates_state"):
        code_has_mutation = bool(_MUTATING_API_RE.search(code))
        code_has_readback = bool(_READBACK_RE.search(code))
        if not (mutation_seen or code_has_mutation):
            return (
                "This task requires a state change, but I have not seen a write API "
                "call yet. Do not complete. Inspect the exact write API docs, perform "
                "the requested mutation, read back the affected records, then complete."
            )
        if not (verified_after_mutation or code_has_readback):
            return (
                "Before complete_task, verify the state change. Run one code block that "
                "reads back the affected app records through app APIs and asserts or prints "
                "the changed ids/fields. Then complete in the following step."
            )
    return None


class ReActAgent:
    def __init__(
        self,
        model,
        preamble: str,
        max_steps: int = 40,
        max_obs_chars: int = 3000,
        system_addendum: str = "",
        retriever=None,
        playbook_renderer=None,
    ) -> None:
        self.model = model
        self.preamble = preamble
        self.max_steps = max_steps
        self.max_obs_chars = max_obs_chars
        # Static text appended to every system prompt (catalog, self-verify, ...).
        self.system_addendum = system_addendum
        # Optional per-task few-shot demo retriever (.render(instruction) -> str).
        self.retriever = retriever
        # Optional per-task generic workflow router (.render(instruction) -> str).
        self.playbook_renderer = playbook_renderer

    def _observation(self, output: str) -> str:
        out = output if len(output) <= self.max_obs_chars else (
            output[: self.max_obs_chars] + "\n...[output truncated]"
        )
        return f"Output:\n```\n{out}\n```"

    def solve(self, world) -> bool:
        """Run the loop on one task. Returns True if the task was completed."""
        if os.environ.get("DETERMINISTIC_STRATEGIES", "1") == "1":
            code = strategy_code(world.task.instruction)
            if code:
                output = world.execute(code)
                if world.task_completed():
                    return True
                # Fall through to ReAct with the failed strategy output visible.
                strategy_msg = self._observation(output)
            else:
                strategy_msg = ""
        else:
            strategy_msg = ""

        system = _render_preamble(self.preamble, world) + self.system_addendum
        instruction = world.task.instruction
        traits = {}
        if self.playbook_renderer is not None:
            system += self.playbook_renderer(instruction)
            try:
                from harness.playbooks import infer_task_traits
                traits = infer_task_traits(instruction)
            except Exception:
                traits = {}
        if self.retriever is not None:
            # Per-task: retrieve similar solved train tasks as worked examples.
            system += self.retriever.render(instruction)
        s = world.task.supervisor
        task_msg = (
            "Using these APIs, now generate code to solve the actual task:\n\n"
            f"My name is: {s.first_name} {s.last_name}. My personal email is {s.email} "
            f"and phone number is {s.phone_number}.\n"
            f"Task: {instruction}\n\n"
            "Begin. Remember: exactly one python code block per turn."
        )
        messages: list[dict] = [{"role": "user", "content": task_msg}]
        if strategy_msg:
            messages.append({
                "role": "user",
                "content": "A deterministic workflow attempt ran first but did not complete. "
                           "Use this output to recover, avoid duplicate side effects, and continue.\n"
                           + strategy_msg,
            })

        no_code_streak = 0
        mutation_seen = False
        verified_after_mutation = False
        for _ in range(self.max_steps):
            reply = self.model.complete(system, messages)
            code = find_code_block(reply)

            if code is None:
                # Model narrated without emitting a block — nudge rather than
                # executing prose as Python.
                no_code_streak += 1
                messages.append({"role": "assistant", "content": reply.strip() or "(no content)"})
                messages.append({"role": "user", "content": _NO_CODE_NUDGE})
                if no_code_streak >= 3:
                    return False  # stuck narrating; bail rather than burn steps
                continue

            no_code_streak = 0
            guard = None
            if os.environ.get("COMPLETE_GUARD", "0") == "1":
                guard = _completion_guard(code, traits, mutation_seen, verified_after_mutation)
            if guard is not None:
                messages.append({"role": "assistant", "content": f"```python\n{code}\n```"})
                messages.append({"role": "user", "content": guard})
                continue

            code_has_mutation = bool(_MUTATING_API_RE.search(code))
            code_has_readback = bool(_READBACK_RE.search(code))
            output = world.execute(code)
            if code_has_mutation:
                mutation_seen = True
                verified_after_mutation = code_has_readback
            elif mutation_seen and code_has_readback:
                verified_after_mutation = True
            messages.append({"role": "assistant", "content": f"```python\n{code}\n```"})
            messages.append({"role": "user", "content": self._observation(output)})
            if world.task_completed():
                return True
        return False
