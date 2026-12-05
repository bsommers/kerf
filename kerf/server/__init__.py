"""Headless job server (plan A28): a persistent job queue behind a Unix socket and loopback TCP.

Clients may submit, check, preview and queue jobs. A burn starts only after a local operator
confirms it over the Unix socket (same uid), and it always runs through ``JobService.start``.
"""
