# agents/lmnop/handlers/cron.py — the platform's agent-cron@lmnop.service runs ./bin/tick every
# 15 minutes (app-manifest `command:`), which execs `uv run --frozen python -m
# agent_runtime.handlers.cron --name lmnop` only when the schedule gate opened a run. This
# one-liner is the documented per-trigger shim, for running the same handler by hand (without a
# run opened by the gate, run-start answers not_due and the agent stops).
from agent_runtime.handlers.cron import main

if __name__ == "__main__":
    main()
