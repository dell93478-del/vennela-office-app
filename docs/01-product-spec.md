# 01 — Product Specification

## Problem

The owner is an RTO/RTA agent (mediator). Customers call him to book driving-licence tests, transfer vehicle registration (RC) after a sale, pay challans, buy insurance, and ask about the status of their documents. He previously employed 2–3 workers to answer calls and manage requests, but they missed deadlines and took frequent leave, so he carries most of the load alone. Calls go unanswered while he is at the RTO office or on the portal. He keeps several paper notebooks (one per RTO office) to track cards and payments.

## Goal

1. An AI phone agent (Ravi) that answers every call politely in the customer's language, captures what they need, answers status questions truthfully, keeps the customer calm and informed, and gives the owner a clean queue of work.
2. An office app that replaces the paper notebooks and keeps the full history of every customer, document, card and payment.
3. Later, a Portal Helper that removes most manual typing on government portals.

The owner keeps control of everything that needs judgement, legal responsibility, OTPs or money.

## Users

| User | Needs |
|---|---|
| **Customer** (caller) | Quick answer; feels heard; knows next step, documents needed and status; WhatsApp updates |
| **Owner** | Fewer calls; every request captured with details; one register for all offices; payment balances; recordings; control of bookings and payments |
| **Builder (Dell)** | Maintainable code, easy to test, logs to debug |

## Languages

English, Hindi and Telugu, including code-mixing. Telugu is the default (Hyderabad). The agent replies in the caller's language and must NOT switch language just because the caller says a vehicle number or an English RTO term.

## Services in scope (v1)

| Service | Agent does | Owner does |
|---|---|---|
| Learner licence (LL) | Collects details, sends document checklist, creates request | Applies on Sarathi, books test slot, enters date |
| Driving licence (DL) | Collects LL number and details, creates request | Books DL test slot, enters date |
| RC transfer | Collects vehicle number, seller/buyer details, office | Prepares forms, applies on Vahan, books inspection |
| Duplicate RC / loan removal / address change | Collects vehicle number and need | Applies |
| Challan | Collects vehicle/challan number | Checks and pays; collects money |
| Insurance | Collects vehicle number, type, new/renewal | Prepares quote |
| Status enquiry | Explains the real current stage from the DB | Keeps stages updated |
| Other | Takes a message | Calls back |

## Out of scope (v1)

- Agent taking or discussing payments.
- Logging in to portals automatically, solving CAPTCHA, entering OTPs, auto-submitting.
- Outbound sales calls (a later "plot listing" project may reuse the core).

## Success criteria (pilot)

| Metric | Target |
|---|---|
| Forwarded calls answered | 100% |
| Requests captured with all required fields | ≥ 90% |
| Correct reply language | ≥ 95% |
| Wrong or invented status/date given | 0 |
| Unnecessary handoffs | < 15% |
| Owner time on calls | −50% |
| Paper notebooks still in use after 1 month | 0 |

## Constraints

- Budget: roughly ₹2,500–4,000/month running cost plus the voice platform plan.
- Compliance: AI disclosure and recording consent on every call (India DPDP Act); minimal data; customer data deletable on request; ID document scans auto-deleted 6 months after the job is done.
- Must work when the owner is unreachable; never leaves a customer waiting for him on the line.
