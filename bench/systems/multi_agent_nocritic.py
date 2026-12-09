"""Ablation: the multi-agent system without the LLM Critic (automatic checks only)."""
from bench.systems import multi_agent as _m
from bench.systems.multi_agent import *  # noqa: F401,F403


def solve(task, run: int = 0) -> dict:
    _m.USE_CRITIC = False
    try:
        return _m.solve(task, run)
    finally:
        _m.USE_CRITIC = True
