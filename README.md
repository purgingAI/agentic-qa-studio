# Agentic QA Studio

A test workbench for QA teams where an AI agent does the reading and the driving:
it learns each product from its source code, tells testers what changed and what to test,
writes test cases from a Jira ticket or a release scope, and then runs them live in a
browser or on a real Android phone while the tester watches.

It is a FastAPI app with a plain HTML/JS front end (no build step) on top of a
Playwright + pytest framework.

> All company names, hosts, accounts and test data in this repository are placeholders
> (`OpenWallet`, `example.com`). Point the product models at your own repositories and
> environments to use it.

## What it does

| Area | What the tester gets |
|---|---|
| **Product models** | One model per product (web portal, admin console, Flutter app, APK-only app). Each is built from git: front-end screens and API calls, back-end endpoints, and the existing tests, linked into one graph. |
| **What's New** | Recent changes on the main branch, grouped into features, each with a plain-language summary and what to test. |
| **Jira Tickets** | Paste a ticket link. The Studio reads the ticket, finds the commits that carry its key, maps them to screens and endpoints, and generates test cases grounded in that code. Cases can also be uploaded from a spreadsheet. |
| **Release Scope** | Paste a scope (tickets, a requirements page). It plans the release across products, shows a readiness matrix (built / API only / missing), and writes cases per product in parallel. |
| **Live Agent** | Runs cases for real. Web products through Playwright with numbered elements; mobile apps by looking at the screen and tapping. Products run in parallel lanes, each with a live view. |
| **Learned replay** | A passing run is saved as a recipe, so the next run of the same case replays without asking the model at every step. |
| **Devices** | Real phones first (USB or Wi-Fi), emulators second. A small helper on the tester's laptop connects phones to a Studio running on a server. |
| **Classic Test Studio** | Author test cases, run pytest with live output, read a self-contained HTML report with a screenshot per step. |

## How a run flows

```
ticket / scope ──► plan ──► test cases ──► live agent ──► verdict + evidence
                    ▲            ▲              │
        product model (git)   code graph     recipes saved for replay
```

The model proposes; the tester decides. Generated cases are marked *grounded* only when
the screens and endpoints they cite exist in the code graph, otherwise *unverified*.
Logins are typed into the Studio and kept in memory only; they are never written to disk.

## Quick start

```bash
./run.sh setup        # venv, dependencies, Playwright's Chromium, creates .env
./run.sh              # http://127.0.0.1:8012
```

Windows: `.\run.ps1 setup` then `.\run.ps1 studio`.

Then:

1. Edit `studio/products/*/product.yaml`: repository paths, branch, environment URLs,
   login selectors, Android package names.
2. Open the Studio, pick a product in the top bar, and sign in from the box at the
   bottom left (product logins and Jira).
3. The agent uses Claude. Either set `ANTHROPIC_API_KEY` in `.env`, or have the
   Claude Code CLI installed and signed in (`claude -p` is used when available).

## Layout

```
studio/
  main.py, runner.py, store.py     the web app and the pytest runner
  brain/
    sources.py index_fe.py index_be.py index_flutter.py apk_scan.py   reading the products
    graph.py whatsnew.py                                              the code graph, recent changes
    jira.py tickets.py testgen.py sheets.py                           tickets and test cases
    scope.py                                                          release scope and readiness
    agent.py devices.py helpers.py                                    the live runner, phones
    llm.py creds.py api.py
  helper/phone_helper.py           runs on a tester's laptop, connects phones to the Studio
  products/<id>/product.yaml       one file per product model
  templates/, static/              the UI
framework/                         Playwright page objects, waits, reporting
tests_pw/                          one folder per test case (two samples included)
tests_unit/                        the framework checking itself, offline
deploy/                            running the Studio on a shared server
```

## Phones

- **USB**: plug in a phone with USB debugging on; it appears under Devices.
- **Wi-Fi**: Devices → Add phone over Wi-Fi (pairing code), or switch a USB phone to Wi-Fi.
- **Studio on a server**: run `python studio/helper/phone_helper.py` on a laptop that can
  see the phone. It connects out to the Studio; nothing needs to reach the laptop.

Apps that block screenshots (`FLAG_SECURE`) cannot be driven by vision; use a test build
without that flag.

## Running on a server

`deploy/run_server.sh` starts the Studio over HTTPS (`QA_CERT`, `QA_KEY`) and can sit
behind an existing sign-in (`QA_AUTH_DIR`, `QA_LOGIN_URL`). Do not expose it without a
gate: it holds test logins in memory and drives a live test environment.

## Safety

- Test runs are read-only unless a case is tagged `mutating`.
- Free-text prompts pass through `studio/guardrails.py` before anything runs.
- Anything the suite creates carries the marker `auto` in its name, and only marked data
  is ever cleaned up.
