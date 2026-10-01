"""Data-quality checks for the infdb-basedata-buildings tool.

Each check is a standalone ``.sql`` file under ``checks/sql`` that returns the
rows violating an expectation (an empty result means the check passed). Checks
run after the tool's SQL pipeline has finished for an AGS and report their
outcome to the log only; they never modify the database.
"""
