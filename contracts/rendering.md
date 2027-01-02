# How a message is shown

Both clients, the dashboard and ARGUS Field, show the same message the same way. This page is the rule;
[`fixtures/messages.json`](fixtures/messages.json) is one example of each type with the card it must give, and the tests
of the backend, the web and the Flutter client all read it. **Change the rule, the examples and both clients together.**

A message becomes a *card*, a plain value with nothing of any toolkit in it:

| Field | Meaning |
|---|---|
| `style` | `bubble`: words of a person or of ARGUS. `event`: a coloured block. `line`: one quiet line |
| `tone` | `neutral`, `ok`, `info`, `warning`, `critical`: never the only sign, `badge` says it in words |
| `badge` | A word or two, or nothing |
| `title` | One line, or nothing |
| `body` | Text. In a `bubble`, the message's `text`; it is Markdown only for `argus.*` |
| `facts` | Pairs of name and value, in this order |
| `live` | Whether the message is a copy of a state somebody else owns, and may be out of date |

## Rules

1. **Deleted** (`deleted_at`): style `line`, tone `neutral`, body `This message was deleted`, and nothing else.
2. **Tone of a severity**: `critical`, `major`, `invalid` → `critical`; `minor` → `warning`; `info` → `info`; `ok` → `ok`.
   **Tone of a priority**: `emergency`, `critical` → `critical`; `warning` → `warning`; `info` → `info`.
3. **By type**

| Type | style | tone | badge | title | body | facts |
|---|---|---|---|---|---|---|
| `chat.text`, `chat.attachment` | bubble | neutral | | | `text` | |
| `chat.broadcast` | event | priority; `neutral` when withdrawn | `Announcement`, `Emergency` for that priority, `Withdrawn` when `cancelled_at` | `payload.title` | `text`, unless it is the title | |
| `machine.status` | event | severity, else `info` | `Machine` | `previous → state`, or `state` | `details` | |
| `machine.event` | event | severity, else `info` | `Event` | `title` | `details` | each of `values` |
| `alarm.raised`, `alarm.updated` | event | severity | the severity in capitals | `pv`, else `alarm` | `message` | `Status`, `Value`, `Alarms` when `count` > 1 |
| `alarm.acknowledged` | line | neutral | `Acknowledged` | `pv`, else `alarm` | | `By` |
| `alarm.cleared` | event | ok | `Cleared` | `pv`, else `alarm` | `message` | `Status`, `Value` |
| `maintenance.event` | event | `warning` when `started`, else `info` | `Maintenance: ` and the state | `title` | `details` | `Ticket` |
| `system.event` | event | severity, else `ok` when `resolved`, else `info` | `System` | `title` | `details` | `Component` |
| `asset.reference` | event | neutral | the first reference's `kind`, first letter capital, `_` as a space | its `label`, else its `uid` | `note` | |
| `logbook.entry` | event | neutral | `Logbook` | `title` | `excerpt` | `Entry` |
| `argus.response` | bubble | neutral; `warning` when `failed` | `ARGUS`, and ` (failed)`, ` (stopped)`, ` (writing)` | | `text` | |
| `argus.insight` | bubble | info | `ARGUS` | `title` | `text` | |

   Of an ARGUS message, `payload.sources` are shown small under the text, as "Looked at". While `state` is `writing` and there is no
   text yet, the client shows that something is coming; the message then grows by itself.

4. `live` is true for `alarm.*` and `machine.status`. The client says when it was reported, and links to the live value;
   it never offers to acknowledge the alarm: that is done where the alarm server is.
5. **A type or a version the client does not know**: style `event`, tone from the severity (else `neutral`), badge the
   type, body `text`. It is never hidden and never an error.
6. A fact without a value is left out. Numbers are written as they come.
7. `actions` are offered only when the client can do them and the person may. An unknown action is left out.
8. A link in a text is a link only when it is `http` or `https`. HTML in a text is text.
