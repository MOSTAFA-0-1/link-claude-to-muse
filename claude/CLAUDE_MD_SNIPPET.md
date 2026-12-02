# Opting a project in

Muse only receives work from projects that say so in their own `CLAUDE.md`.
Add ONE of these lines to the project's `CLAUDE.md` (the project root):

    Muse: allowed

or, for a project whose code may be shared with outside tools anyway:

    Data policy: PUBLIC

`Muse: not allowed` always wins. A project with neither line is refused.

Optional, also in the project's `CLAUDE.md`, to help Claude write good tasks:

    Muse tasks: research, writing, media, and precise changes under src/ and tests/.
