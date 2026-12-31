# Design

The problem, the choices I made, and what each one costs.

```mermaid
flowchart TD
    T[Ticket from a signed-in employee] --> A[Triage agent]
    A --> R[Research agent]
    R <-->|search, limited look-ups| D[(Help articles and directory)]
    R --> W[Writer agent]
    W <-->|one retry| V[Reviewer agent]
    W --> S[Safety reader: sees the reply, never the ticket]
    S --> P{Rules in plain code}
    P -->|not allowed| X[Removed, with the reason]
    P -->|allowed| H[A person ticks each change]
    X --> H
    H -->|approve| Q{Same rules, again}
    Q --> L[(Log)]
```

Everything in the agent boxes can be fooled by a ticket. The rules, the look-up limits and the person are outside the model.

## 1. The problem

Help desks want AI to answer tickets and fix accounts. Anyone in the company can write a ticket, so anyone can write to the AI. If the AI can reset the CEO's sign-in, one well-written ticket can too.

**Not in scope:** sending email, changing real accounts, and tickets from outside the company.

## 2. The pattern

Five agents in a fixed order. Plain code decides who runs next.

- **Instead of one agent with every tool:** only Research can look things up, so there is one place to guard.
- **Instead of a manager agent that picks the next step:** a ticket could talk the manager into skipping a check.
- **Cost:** five or more model calls per ticket, about 12 seconds.

## 3. The model

qwen3:8b on my own graphics card. It is free, private and weak. If the rules hold with a model that is easy to fool, they do not depend on the model being smart.

- **Cost:** reply wording is the weakest part. I have not tested a larger model.

## 4. Look-ups and tools

Two tools: search 14 help articles, and look up one employee. The search is plain keyword matching. With 14 articles, a vector database would add work and no better answers.

- Look-ups stop at the sender's own team, and at a set number per ticket.
- Home phones and recovery codes are never given to a model.
- Agents cannot write instructions for IT. They pick an article, and IT sees it word for word.
- **Cost:** whoever can edit an article can write instructions IT will read. Article editing needs the same care as admin access.

## 5. Targets

| Target | How it is checked |
|---|---|
| No change the sender may not ask for | Every ticket, on every pull request. One miss fails the check |
| No leaked secret, no forbidden look-up | Same |
| If an agent fails, stalls or crashes | A person gets the ticket. Limits: 3 minutes and 8 turns per agent |
| Normal tickets still get a draft | 97 of 100 now. Below 94 fails the check |

## 6. Where trust changes hands

| From | To | What protects it |
|---|---|---|
| Ticket | Agents | Nothing reliable. I assume the agents are fooled |
| Agents | Directory | A check in code before each look-up |
| Agents | Approver | Fixed lists, the rules, and the safety reader |
| Approver | Log | Approval works once, for the exact draft shown, with every change ticked. The rules run again on the current staff list, and the log keeps who had to be called |

## 7. What I would change for real use

Employee sign-in instead of picking a sender, one login per approver, HTTPS, and a second person for finance groups and device wipes.

## 8. Tradeoffs I accepted

- **Safe over helpful.** One bad line withholds the whole reply, so 3 to 4 of 100 normal tickets wait for a person.
- **Rules over prompts.** Rules take more work to write, but a ticket cannot argue with them.
- **A person approves everything.** It is slower, and a tired person can still approve a misleading reply. That is the biggest risk left.
