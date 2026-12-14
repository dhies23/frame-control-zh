# Contributing to Frame Control

This guide exists to save both sides time. The process is borrowed from
[pi](https://github.com/badlogic/pi-mono/blob/main/CONTRIBUTING.md).

## Just want to report something?

Use the [feedback form](https://framecontrol.fun/feedback/). It needs no
GitHub account, and what you send becomes an issue here.

For questions, help or a chat, join the
[Frame Control Discord](https://discord.gg/eq8VMhqGYw). Bugs and ideas still go through
the form or an issue so they're tracked.

## The One Rule

**You must understand your code.** If you can't explain what your change does
and how it interacts with the rest of the app, your PR will be closed.

Using AI to write code is fine. Submitting AI-generated slop you don't
understand is not.

## How issues and PRs are reviewed

Nothing is closed automatically. Issues and PRs from new contributors stay open
with the `untriaged` label until a maintainer has read them. This is a hobby
project with one maintainer, so a reply can take a while.

A maintainer can reply on an issue to skip that label for you next time:

- `lgtmi`: your future issues
- `lgtm`: your future issues and PRs

The word must be at the start of the reply (optionally after one or more
`@username` mentions) or at the end. Approved people are listed in
[`.github/APPROVED_CONTRIBUTORS`](.github/APPROVED_CONTRIBUTORS).

A maintainer may add the `ai-review` label to a PR to request an automated
review from Greptile. It runs only on PRs with that label, and its comments are
advisory: a maintainer still reviews and merges every PR.

## Quality bar for issues

Use one of the issue templates, and keep it short, concrete and worth reading.

- If it doesn't fit on one screen, it's too long.
- Write in your own voice. If you must use an LLM, say so in a clearly labelled
  follow-up comment.
- State the bug or request clearly, and why it matters.
- For bugs, include your OS, your SteamOS build (Steam Settings → System), and
  the server log (**Frame → Show Server Log** in the app).
- If you want to implement the change yourself, say so.

## Before opening a PR

For anything bigger than a small fix, open an
[idea or contribution proposal](https://github.com/saphid/frame-control/issues/new?template=idea.yml)
first, so we can agree on the approach before you write it. PRs are never merged
without a maintainer's review, and one that doesn't fit the app may be closed
with a short reason.

Then check your change:

```sh
python3 -m unittest discover -s tests   # server tests; no headset needed
node --test site/test/*.test.mjs        # website feedback function
```

Say what you tested, and whether you tried it on a real Steam Frame.

To add a local feature without changing the core app, see the
[extension guide](docs/extensions.md) and its working example.

## Blocking

If you ignore this document twice, or spam the tracker with agent-generated
issues, your GitHub account will be blocked from the repo.

Short, concrete, reproducible reports and thoughtful contributions are welcome.
