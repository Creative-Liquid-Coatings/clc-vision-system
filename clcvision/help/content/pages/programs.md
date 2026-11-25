---
id: page.programs
title: Programs
kind: page
tip: Every inspection program (No.000-999): open it in Studio, put it on trial, approve and activate it.
keywords: programs, revision, approve, activate, trial, draft, studio, recipe
page: programs
path: /programs
order: 2
---
A **program** is the recipe for one part: the cameras it uses, the tools (checks) with their limits, and what the PLC receives. The PLC selects it by its number. Every change makes a new **revision**; old revisions stay for traceability.

## States
### draft
tip: Being edited. Can run as a trial in Test mode, never in Production.

### approved
tip: Checked and approved by Quality. Can be activated for Production.

### active
tip: The program the station runs in Production for this number.

### retired
tip: No longer used; kept for records. Cannot run.

## Buttons
### Open in Studio
tip: Opens the program in Program Studio to change tools, limits and settings (Engineer).

### Trial on station
tip: Runs this revision on the station in Test mode, so you can trigger and look at results. Results are TEST.

### Approve
tip: Quality approves the revision after reviewing its regression results. Needs the Quality role.

### Activate
tip: Makes an approved revision the one used in Production for its number (Engineer).

### Revisions
tip: Shows every revision with who changed what and when.

### Set up a new part
tip: Opens the guided New part flow that builds a program from pictures of a good part.

### Empty program
tip: Opens Studio with an empty program to build it tool by tool.

## Usual steps
1. New part: **Set up a new part** (guided) or **Empty program** (Studio).
2. Try it: **Trial on station**, trigger good and bad parts on the Run screen.
3. Quality reviews and presses **Approve**.
4. Engineer presses **Activate** at a planned changeover.
