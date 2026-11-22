"""Insights from the station's own records: why a part failed, value baselines per check, cycle-time phases, the AI
interface manifest, a per-program report and automatic program identification.

Ported from the original station (gige_qc_station/station_insights.py and the auto recipe selection in webapp.py) as
ideas, not architecture: everything here reads the results store and the stored evidence; nothing moves a camera or
changes a program. The only write is the optional auto-select setting (runtime/autoselect.py), which stays behind the
web layer's roles and the audit trail.
"""
