# Vault Genome marathon

![marathon](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/vault-genome/marathon/main/badge.json)

One AI model lives on five servers in three clouds: Amazon, Google and
Microsoft. It is at work on one of them and trains there, a new state every
fifteen minutes. Once a day, in a minute that a public beacon of randomness
draws, that server loses its power. The model is at work on another one within
about a minute, and nobody touched it.

**The count starts on 1 January 2027 at 00:00 UTC.** [`counter.json`](counter.json)
has the days, the moves, the longest standstill and where the model is now.

## Check it

```
git clone --depth=1 https://github.com/vault-genome/marathon
cd marathon
python3 tools/check.py
```

It reads every line of the record, holds every signature to its key and counts
the marathon again: days, moves and states come out of what the custodians
signed, and out of nothing else. `python3 tools/check.py --all` asks three more
witnesses, whose signatures nobody here can make:

- **AMD**: every heartbeat carries a report of the processor it was written on,
  under a key AMD vouches for;
- **drand**: every number in the record is the one that beacon gave for its
  second. The first of a day drew the day's minute, and each answer of a
  custodian is newer than the number it was asked with;
- **DigiCert and Sectigo**: each day of the record stood when it says it did.

## How the model lives on

```mermaid
flowchart LR
  subgraph S["Five servers, one at work"]
    A["Amazon Ohio"]
    B["Azure Netherlands"]
    C["Amazon Ireland"]
    D["Google Iowa"]
    E["Google Netherlands"]
  end
  subgraph K["Three custodians, two are enough"]
    K1["Google Frankfurt"]
    K2["Amazon Ireland"]
    K3["Azure Netherlands"]
  end
  S -- "heartbeat, signed, every few seconds" --> K
  K -- "the key in parts, to a server that proved itself" --> S
```

The model is Qwen2.5-0.5B-Instruct with an adapter that goes on training, eighty
steps a state. The base is public and lies on every server. A state is what the
training has made of it, 6.6 MB: the adapter, the optimizer, the random numbers
and the place in the data. The next server goes on from the last state that was
sealed, and trains again what was trained since.

1. **Every state is sealed.** The server at work seals each state of the model,
   and the other servers take a copy. A copy is closed: its key is in three
   parts, one with each custodian, and two parts open it.
2. **The custodians listen.** Thirty seconds without a word from the server at
   work, and each custodian decides by itself that it is lost. Two of three are
   enough.
3. **The next server proves itself.** Its processor (AMD SEV-SNP) signs what runs
   on it. Only then do the custodians send it their parts of the key.
4. **The model proves itself.** It answers sixteen fixed questions, and its
   answers are held to those recorded before the move. Then it trains on.
5. **The lost server comes back** and takes copies like the others.

The custodians are machines too, and one of them loses its power every Wednesday.
A fourth stands in reserve and takes the place of one that is gone for two hours.

## What is here

| | |
|---|---|
| [`RULES.md`](RULES.md) | what counts, what ends the count, what the robot may do |
| [`fleet.json`](fleet.json) | the servers and the custodians, each with the key it signs with |
| [`record/`](record) | a file a day: every answer the custodians signed, every draw, every cut |
| [`chips/`](chips) | AMD's certificates for the processors of the fleet |
| [`tools/`](tools) | the check and the robot; Python, with nothing to install |
| [`tests/`](tests) | forgeries planted into a record, the robot's days on a small fleet, its alarms |

The servers and the custodians run
[Vault Genome v0.17.1](https://github.com/vault-genome/vaultgenome-core/releases/tag/v0.17.1),
the programs of the release as they are published. What a fleet is and how to run
one: [the operator's guide](https://github.com/vault-genome/vaultgenome-core/blob/v0.17.1/docs/operator/11_fleet.md).

A weakness is reported as the product's
[SECURITY.md](https://github.com/vault-genome/vaultgenome-core/blob/main/SECURITY.md)
says. Licence: [AGPL-3.0](LICENSE).
