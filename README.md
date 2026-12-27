# clogd-bench

Benchmarks that compare the CLOGD (Compact Log Directives) implementations: how long loading a
configuration takes, how long a filter takes to decide on a record, and how much memory a loaded
configuration holds.

## Scenarios

[`scenarios/scenarios.json`](scenarios/scenarios.json) holds the scenarios every runner times,
in the format of [`schema/scenarios.schema.json`](schema/scenarios.schema.json). A scenario gives
the environment, the sink whose filter is timed, up to 64 records and the decision for each of
them. A runner first checks that it makes those decisions and stops without timing when it
does not, so an implementation cannot look fast by skipping work.

| Scenario | What it shows |
| --- | --- |
| `minimal` | Only `LOG_LEVEL`, the most common configuration |
| `typical` | Two sinks, a handful of channels, a glob and a group |
| `wide` | How rule selection scales: 200 rules with exact names, prefix globs and rules for two names |
| `extended` | Field filters, a field veto and patterns |
| `rejected-early` | Almost every record below its level, as with debug logging left in the code |

## Operations

| Operation | What is timed |
| --- | --- |
| `load` | Reading, checking and compiling the configuration from the environment |
| `allows` | The filter's decision on one record |
| `may_allow` | The early check on severity and channel, before a record is built |
| `baseline` | A plain per-channel level check in the same language, making the same decisions |
| `memory` | The memory a loaded configuration holds, in bytes |

Times between languages mostly measure the language. The comparison therefore also shows
`allows` and `may_allow` as a factor of the baseline in the same language, which does compare
across languages.

## License

MIT
