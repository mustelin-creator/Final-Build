"""Sandboxed simulation of the route-override command submission path.

This package is a *prototype*. It models the command-queue submission path for
Acme Robotics fleet operations so we can reproduce the shift-change latency
problem described in PRD "Command queue latency during shift changes (route
overrides)" and demonstrate candidate fixes behind safe toggles.

Nothing here talks to a real robot, a real database, or any real Acme service.
All costs are modeled with ``asyncio.sleep`` and all data is synthetic.
"""
