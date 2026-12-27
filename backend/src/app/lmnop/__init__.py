"""LMNOP: the daily agent that finds the repos hurting Roadrunner most (flaky, failing,
slow, queue-hogging pipelines) and opens one fix PR per repo per UTC day.

Pure analysis (:mod:`.model`, :mod:`.classify`, :mod:`.analyzer`), I/O (:mod:`.woodpecker`,
:mod:`.github`, :mod:`.store`, :mod:`.collect`), the PR gate (:mod:`.gate`), the agent CLI
(:mod:`.cli`) and the API builders (:mod:`.service`). docs/lmnop.md has the rules.
"""
