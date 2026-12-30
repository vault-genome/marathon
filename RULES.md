# The rules

The first line of the record holds the SHA-256 of these rules, of `fleet.json`
and of every program in `tools/`, and two time stamp authorities have put their
time over it. A change of any of them is a line of its own, and `counter.json`
lists it.

## The count

1. The count starts on 1 January 2027 at 00:00 UTC where the model is at work
   over that minute, and else with the first look that finds it at work.
2. A day is 24 hours. It counts once a look after its end finds the model at
   work: two custodians at least sign that they hear it, and every change of its
   server since the start is a move that two custodians at least signed.
3. A move counts when two custodians at least tell it alike. Its seconds run
   from the last word of the server that was lost to the first state of the
   model that the next server sealed, each by that server's own clock.
4. The longest standstill is the longest of the moves, and of any time the
   model stood and came back where it was.

## What ends the count

The count ends, and the next one starts at zero, when

- the model is on another server and no two custodians signed that move;
- the model stood for more than an hour;
- the owner stopped it, or had to bring it back.

A count that ended stays in `counter.json`, with its days and the reason.

## A person's hand

The owner of the fleet signs two papers: the policy, which names the servers and
the custodians, and the stop list. Every one signed since the start stands in
`counter.json` under `owner_signed`, with its time and its reason. The count
goes on over a policy only where the model was at work and stayed where it was.

One reason is expected. A cloud renews the firmware of its machines about once a
month, and moves a machine to another processor when it has to. A machine that
comes back changed is not let in: its key files do not open, and the custodians
do not know it. The owner looks at it and signs its new papers. The model is at
work on another server meanwhile.

## The cut of the day

1. The day's first round of quicknet, the public beacon of drand, draws the
   minute: 02:00 UTC and as many minutes as its value leaves modulo 1200. Which
   round that is stands fixed, 35319412 on 1 January 2027 and 28 800 more with
   every day. What its value is nobody knows before midnight: the League of
   Entropy's members sign the round then, and the value is the SHA-256 of their
   common signature.
2. In that minute, or in the day's first run of the robot after it, the server
   the model is on loses its power. The robot publishes which one before it asks
   the cloud.
3. On Wednesdays, once the model is at work again, one of the three custodians
   loses its power as well. The same value draws which: divided by 1200, modulo 3.
4. The cut waits while fewer than three custodians answer, a move is under way,
   the model is not at work, or fewer than two other servers are ready. The
   record says why. One server at most is cut on a day.
5. A server of Amazon or Azure stays without power for 48 hours, and comes back
   sooner only where the next cut would find fewer than two others ready. A
   server of Google starts again at once: a reset takes its memory and gives the
   power back.

## The robot

The robot is a workflow of this repository, every half-hour: each run starts the
next one, and GitHub's schedule starts one where that chain broke. In the three
clouds it may switch these machines off and on and look whether they are on. It
has a viewer's pass to the custodians: it may ask them what they know. It cannot
move the model, holds no key of it, and signs nothing in anybody's name.

## The record

`record/` has a file a day and a line an event. A line is JSON in one form (keys
in order, no spaces), and holds the SHA-256 of the line before it. A stamp over
one line fixes every line before it: one is taken with the day's draw, and one
after the cut. The robot writes a line only when `tools/check.py` takes it, and
writes nothing once anybody else has changed the record.

| `kind` | what the line holds |
|---|---|
| `look` | the number that was asked with and the answer each custodian signed over it; in the answer, the last heartbeat of the server at work, signed by that server and attested by its processor |
| `draw` | the round that drew the minute, and what it drew |
| `cut`, `on` | a machine is about to lose its power, or to be given it back, and why |
| `answer` | what the cloud answered |
| `wait` | why the cut waits |
| `stamp` | the RFC 3161 time stamps of DigiCert and Sectigo over the line before |
| `rules` | the SHA-256 of these rules, of the keys and of the programs |

The number in a question is the SHA-256 of the beacon's newest round, the purpose
and the custodian's name (`question` in [`tools/fleet.py`](tools/fleet.py)), so an
answer is no older than that round.

Between two looks the record sees the moves. The custodians' own logs, which have
every second, and the policies are published when the marathon ends; the SHA-256
of the policy is in every answer from the first day.
