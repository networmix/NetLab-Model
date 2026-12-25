# Results and outcomes

This page describes what NetLab-Model gives back to a Python program: a model with its tables, the request
that a question becomes, the answer made from a solver's result, and the JSON document that keeps answers.
Authors of solvers also find here what a result must contain. [The language reference](language.md) explains
how to write the models that the examples read.

## The calls

Most programs follow one path. `read_model` reads and checks a YAML file, `ask` turns one of its questions
into a request, a solver such as NetGraph or NetLab-Sim computes a result, and `attach` checks the result
against the request and returns an `Answer`. The other calls build models from data, inspect them, and pass
models and results between tools.

### Read, build and write models

| Call | Returns |
| --- | --- |
| `read_model(path, libraries=(), *, max_rows=10_000_000)` | the `Model` in a YAML file. `libraries` are the files whose definitions it uses |
| `build_model(document, libraries=(), *, max_rows=10_000_000)` | the `Model` in a program's own maps and lists or in a [`Document`](#a-tools-own-files). Its libraries are maps |
| `write_model(model, *, compact=False)` | the model as the text of one YAML document, or as JSON with `compact=True` |
| `model_document(model)` | the declarations that `write_model` writes, as new plain maps, lists and scalars that the caller can edit |
| `save_model(model, path)` | nothing. It stores the built model in one file |
| `load_model(path)` | the `Model` that `save_model` stored, without reading its source files |
| `model.with_vars(changes)` | a new `Model` in which existing [named values](language.md#2-records-families-and-blueprints) are replaced by those of the map `changes` |
| `model.with_seed(question, seed)` | a new `Model` in which a drawn question has another [seed](#asking-a-question) |
| `bind_sections(document)` | sections of a model with the values of their `vars` filled in, ready to insert into another document |
| `read_document(source, *, name)` | the [`Document`](#a-tools-own-files) in the bytes or text of any YAML input whose root is a map |

The text from `write_model` includes the library definitions, so it is read back without the libraries, and
the model read from it equals the original. Read compact text with `read_model` or `read_document` rather than
with a JSON parser: a model with numeric or very long map keys, or with integers of several hundred digits, is
written in a tagged form that only these two understand.

`load_model` refuses a damaged file and one stored by another version, with rule `stored-form`. Rebuild the
model from its source and save it again.

`bind_sections` checks the grammar of the sections, including conflicts between bindings, but not whether the
elements they name exist. It keeps the definitions that address patterns read, and leaves variables bound
inside the sections as they are written. `build_model` checks references and row limits once the sections are
part of a whole document.

`max_rows` is a positive integer that sets the [build limit](limits.md#rows-per-build). It has no effect on
equality, digests or stored files. `with_vars` and `with_seed` build under the limit of the original model,
but a model opened with `load_model` has the default one. To edit such a model under another limit, first
rebuild it with `build_model(model_document(model), max_rows=N)`.

### Group the builds of a recipe

A program that builds many variants of a model, such as a runner of build recipes, can put the builds of one
recipe in a `with build_session():` block. Inside it, `write_model(model, compact=True)` keeps the JSON text
of each section and writes only the sections that changed since the previous call. The text is the same as
outside a session.

A session also checks the library itself. Every 32nd build made inside sessions is assembled a second time
from the same inputs, without running the program's own step again, and the two outcomes are compared: tables,
places, written text, digests and refusals. The count runs on through all sessions of a process, so short
recipes are checked too. Set the environment variable `NETLAB_CHECK_EVERY_BUILD=1` to check every build in a
session, for example in continuous integration; each build then takes at least twice the work.

A difference raises `BuildMismatch`, whose message names what differed. It means a fault in NetLab-Model, and
results of the run should not be used. `BuildMismatch` derives from `BaseException`, so a runner that catches
`Exception` for each job stops instead of passing on to the next one.

### Inspect a model

| Call or attribute | Returns |
| --- | --- |
| `select(model, selection)` | the elements that a selection with its section key finds, as `Rows(kind, rows)` in address order |
| `failure_pool(model, selection, *, allow_empty=False)` | the `Rows` that a [failure set](language.md#10-failures-and-maintenance) with this selection, written without its pick fields, would draw from. A selection that finds nothing is refused unless `allow_empty` is true |
| `failure_policy(model, name)` | the modes of a failure policy, each a `PolicyMode(weight, effect, failures)`, in written order |
| `model.question_studies` | a `Relation` from each question to the failure rows that its `failures` field selects, with groups expanded, or `None` if no question selects failures |
| `question_limits(model, question)` | the limits that a question states, each a `QuestionLimit(bound, key, limit, demands, rows)` |
| `planned_demands(model, question)` | the demand of a question, as `PlannedDemands(demands, rates, timeline)` |
| `value_sources(model, question, reach)` | the [failures that follow a value](language.md#failures-that-follow-a-value) in a time question, as `ValueSource` records |
| `cause_labels(model, causes)` | a pair of failure address and element name for each cause of a case or of a trace, in the order given |
| `installed_equipment(model)` | the platforms and the optics at the ends of wires, default optics included. It needs no prices or power |
| `model_cost(model)` | the [exact cost and power](#quantities-by-question-type) of the model, in total and by hierarchy level |
| `model.vars` | the top-level named values in force, read-only, with those of the libraries |
| `model.sources`, `results.sources` | a `Source(name, data, library, part, overrides)` for each input, the model document first |
| `model.places` | every `Place` that a declaration was read from. `model.place(id)` gives one of them |
| `model.link_capacity_place(link, sender)` | the `Place` where the capacity of a link is written for the direction from `sender`. Both arguments are rows |
| `view_digest(model)` | the digest of the network and its domains, `sha256:` and 64 hexadecimal digits |
| `routing_mask(model.domains)` | a boolean for each domain row, true if the domain states forwarding, meshes, drain or transit and so is a routing domain |

In a policy, each item of a mode's `failures` is a `PolicySet(members, pick, amount, effect, chances, name)`.
Its `members` are the `Rows` it draws from. `pick` is `"any"` or `"probability"`, with an exact number or a
word such as `steady_state` in `amount`, and `None` if every member fails. With `probability: steady_state`,
`chances` gives the exact chance of each member in the order of `members`. An `effect` of `None` means that
the set has the effect of its mode. `name` is the address of a set that the mode names, and `None` for one
written inside the mode.

`question_limits` follows the order of `QUESTION_LIMITS` and, within one field, that of the written list.
`bound` is the field, and `rows` has the demand rows that the limit covers. For an item of a list, `key` is
its position and `demands` the selection written there; both are `None` for a single number. `max_utilization`
applies to links, so its `rows` is `None`.

In `PlannedDemands`, `rates` gives an exact rate for each row of `demands`, a `RequestDemands`, with the mean
of an uncertain scale. The question's own `scale`, its exclusions and rounding are not applied, so the call
needs no answer from a question that supplies the scale. The rates are those at the time of a static question
or at the start of a time question, whose later rates are in `timeline`, a `DemandTimeline`.

For `value_sources`, `reach` maps a section and a field, such as `("nodes", "attrs.version")`, to addresses
and to the values that each of them can take besides its own. The result does not depend on what the campaigns
of the question reach, so one `reach` lets you compare two models. The failures that the campaigns can
actually bring are in the request, under `time.value_sources`.

In a `Source`, `name` is a path, the name given to `read_document`, or `<records#N>` for maps given to
`build_model`, whose `data` is `None`. Otherwise `data` holds the bytes that were parsed. `part` is the key
path of the part that was built, and `overrides` lists by key path each value that `with_vars` or `with_seed`
supplied.

### Ask questions and exchange results

| Call | Returns |
| --- | --- |
| `ask(model, name, *, answers=None, results=None, base=None, at=None, before=False)` | the `Request` for a question. `answers` maps the questions that supply a scale to their answers, and `results` holds recorded tables. The last three serve a [question on the state of a run](#asking-a-question) |
| `attach(model, request, result)` | the `Answer` made from a solver's result, after checking the two against each other |
| `read_results(path, *, max_rows=10_000_000)`, `build_results(document, *, max_rows=10_000_000)` | the `Results` in a file or a map that holds `results`, `time_runs` or both: recorded forwarding for `ask` and time tables to read |
| `forwarding_records(answer, names, *, producer=None)` | the forwarding tables of a replay answer as a document for `build_results`. `names` maps each (study index, case index) to the name of its table |
| `project_answers(model, answers, *, versions=None)` | an [answers document](#answers-documents) with attached answers of one model, ready to write as JSON |
| `project_placement_case(answer, study, case)` | one case of a computed placement as that document writes it, also for an answer to `request.for_case(study, case)` |
| `project_study(study)` | the plan state and cases of a static study as that document writes them, without readings |
| `read_answers(path, *, model=None)`, `build_answers(document, *, model=None)` | a checked copy of an answers document from a file or a map, with exact amounts as they are written. Give the `model` to compare the two |

### Names, numbers and versions

| Call or constant | Gives |
| --- | --- |
| `MODEL_SECTIONS` | the sections that a model document can have |
| `valid_name(name)` | whether a text is a legal name in a model, for example for a variable |
| `address_order(address)`, `task_order(identity)` | sort keys. Addresses compare step by step, with numeric indices before names. Tasks compare by plan, kind and target, as in a plan state |
| `model_number(value)` | the exact number that a model means by an `int`, `float` or `Fraction`: 1/10 for the float 0.1 |
| `number_text(value)` | that number as text, `0.1` if its decimal form ends and `1/3` if it does not |
| `flow_excused(sources, destinations, down)` | whether a case excuses a flow, which holds if all its sources or all its destinations are down. The arguments are rows or addresses |
| `version_mismatch(package, neighbor)` | a `VersionMismatch(version, needed, installed)` if the installed `neighbor` is outside the bounds that the metadata of the installed `package` writes. It is `None` if the version fits or either package runs from a source tree |

## The outcomes of a call

A call that cannot accept its input raises `Refused`, and one that lacks an input raises `MissingInput`. Both
are subclasses of `ValueError`. A plain `ValueError` means that the program used an object wrongly, for
example with a row number outside a table, a case that a study does not have or a result of another request.

| Exception | Carries | Raised when |
| --- | --- | --- |
| `Refused` | `refusals`, each a `Refusal(rule, message, places, elements, missing_rule)` | a file, document, address, selection or question fails a check. A file that cannot be read is refused too |
| `BoundRefused`, a `Refused` | also the `studies` that were computed | `attach` cannot give a [verdict or a largest scale](#quantities-by-question-type) because a case has no answer |
| `MissingInput` | `names` | `ask` needs the answer of a question that supplies a `scale`, to be given in `answers`, or `forwarding_records` lacks a name for a table |

The `rule` of a refusal is a short stable word from [the list of refusals](language.md#17-refusals), and its
`message` says what is wrong. `places` tells where, as `Place(source, line, column, key_path)`. A place in a
file prints as `file:line:column`, and one in a map given to `build_model` as its key path, such as
`<records#1>/network/links/l`. `elements` names the model elements involved. With rule `missing-rule`,
`missing_rule` names the rule that the language lacks.

A model with several faults is refused with all the faults that the first failing check finds, sorted by
place. Once they are corrected, a later check can find others.

An exception can be pickled, for example to return it from a worker process, and keeps its message and fields.
Only `BoundRefused` loses its `studies`, which stay in the process that made them.

Two mistakes in the use of a [`Document`](#a-tools-own-files) have errors of their own: a key path that names
nothing raises `KeyError`, and a document given to `build_model` as a library raises `TypeError`.

```yaml
# outcomes.yaml
network:
  nodes: {a: {}, b: {}, c: {}}
  links:
    ab: {ends: [a, b], capacity: 10}
    bc: {ends: [b, c], capacity: 10}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands:
  ac: {source: a, destination: c, rate: 4}
questions:
  most: {type: max_scale, demands: ac, resolution: 0.01}
  scaled: {type: placement, demands: ac, scale: most}
```

```python
from netlab_model import MissingInput, ask, read_model

model = read_model("outcomes.yaml")
try:
    ask(model, "scaled")
except MissingInput as outcome:
    print(outcome.names)
```

```text
('most',)
```

## The model's tables

A `Model` does not change after it is built. It has one table per kind of element, with a row for each element
in [address order](language.md#3-addresses-and-selections): `model.nodes`, `links`, `link_members`,
`physical`, `domains`, `demands`, `failures`, `maintenance`, `questions`, `components`, `results`, `health`
and `campaigns`. A link record can make several links. `links` has a row for each of them, and `link_members`
one for each record and member that declares them. `model.tables()` returns all tables by name in this order,
which `model.kinds` lists, and `model.units` holds the units, each a `Stated(value, place)` or `Absent()`.

Arrays and maps that belong to a model are read-only, also after `load_model`. To change the model, edit the
plain data from `model_document` and pass it to `build_model`.

| A table's | Gives |
| --- | --- |
| `len(table)` | its number of rows |
| `addresses` | the address of every row |
| `address(rows)` | the addresses of the given rows |
| `rows(addresses)` | the rows that one address or a sequence of them names, in the order given. The address of a record that makes several links gives them all |
| `row(address)` | the one row that the address names. An address of several rows is refused |
| `value(name, row)` | the value that the model uses for a field of one row, or `None` if the row has none |
| `effective_at(name, row)` | the same value with the ids of the places it comes from, as `(value, places)`, or `None` |
| `column(name)` | one field over all rows, as written. The name is that of a field, a dotted path into it, or `attrs.<tag>` |
| `effective(name)` | the values that the model uses for a field, over all rows |
| `relation(name)` | a field, or a derived set, that holds several elements per row |
| `links.identity(row)` | the address of a link and its two ends as text, `up (leaf[1], spine[1])` |
| `links.link_rows(triples)` | the rows of links given as `(address, end, end)`, with the ends in either order |
| `links.reference(row, sender)` | how an answers document names a link, `{"link": "ab"}`, or its direction from a node row, `{"link": "ab", "from": "a"}`. If a record makes several links with one address, a link also has its `ends` and a direction its receiving end in `to` |
| `links.circuit_carriers(row)` | the carriers of a link with a `via` map |

`value`, `column`, `effective` and `relation` refuse a name that the table cannot have. `get_column`,
`get_effective` and `get_relation` return `None` instead. They look up only what is stored under exactly that
name, so `get_column("attrs.role")` is `None` even where `column("attrs.role")` has values.

A row number identifies an element only within one model. To match elements of two models, compare addresses.
The reads that take several row numbers (`address`, `decode` and `take` of a column, `take` of a relation, and
`loads` and `load_rows` of a study) want a sequence or a one-dimensional array of integers from 0 to one less
than the length of the table; NumPy integers count as integers. Anything else raises a `ValueError`, which
names the position of a wrong number: `address([0, True])` gives
`address: position 1 holds True, not a row number`. Addresses, too, come as one text or as an ordered
sequence, and `rows` refuses a set or a map with rule `type`.

### Written and effective values

`column(name)` holds what records and rules write. Its `state` is `State.STATED` (1) or `State.ABSENT` (0) for
each row, and its `place` an id for `model.place(id)`, or -1 where nothing is written. `decode(rows)` returns
the values: an `int`, a `Fraction` for an exact ratio, a `float` for a binary number as written, text, a flag,
the address for a reference, or `Absent()`. `value_at(row)` returns one value and raises `ValueError` where
nothing is written.

`effective(name)` is an `Effective`, which holds what the model uses: the written value or, without one, a
value given by a holder, a default, or the sum over the links that a link holds. Its `value` is a column.
`places` is a relation to every statement that the value rests on. If one row states the value, `source` is
that row and `source_kind` the position of its table in `model.kinds`; both are -1 for a default, for an
absent value and for a value that rests on several statements. The capacity that a partial cut leaves is a
matter of the case, not of the table: see [`case_capacities`](#asking-a-question).

A relation gives the target rows of one row with `targets_at(row)`, and those of all rows at once in `offsets`
and `targets`. It also has a `state` for each row.

```yaml
# tables.yaml
network:
  nodes: {x: {}, y: {}, z: {}}
  links:
    xy:
      ends: [x, y]
      links:
        p1: {ends: [x, y], capacity: 10}
        p2: {ends: [x, y], capacity: 15}
    yz: {ends: [y, z], capacity: 30}
```

```python
from netlab_model import read_model

model = read_model("tables.yaml")
links = model.links
rows = range(len(links))
capacity = links.effective("capacity")
print(links.column("capacity").decode(rows))
print(capacity.value.decode(rows), capacity.source.tolist())
print([str(model.place(int(place))) for place in capacity.places.targets_at(0)])
print(links.link_rows([("xy/p2", "y", "x")]).tolist(), links.rows(["xy"]).tolist())
```

```text
[Absent(), 10, 15, 30]
[25, 10, 15, 30] [-1, 1, 2, 3]
['tables.yaml:8:38', 'tables.yaml:9:38']
[2] [0]
```

The holder `xy` writes no capacity, so its column has `Absent()`. Its effective capacity of 25 is the sum over
the two links it holds and rests on their two statements.

### Equality

`model_a == model_b` compares what the models write, not the values that result. A capacity written in a
record and the same capacity set by a rule make two unequal models with equal tables. To compare values,
compare the tables, or compare `view_digest(model)` for the network and its domains.

## A tool's own files

A tool often has YAML input of its own beside its models, such as a recipe of build steps or a settings file.
`read_document(source, name=name)` reads it under the rules of a model file: UTF-8, each key once, only plain
values that YAML 1.1 and 1.2 read alike, and no null, anchor, alias, merge key or unquoted date. The tool
opens the file itself and passes the bytes or text it read, so a file is read with
`read_document(path.read_bytes(), name=str(path))`. Input that breaks a rule, or whose root is not a map, is
refused with the line and column of every fault, under the given `name`.

The `Document` that it returns answers three questions about a value, which is named by its key path. A key
path consists of map keys as they were read and of `Index(i)` for positions in a list. One that names nothing
raises `KeyError`.

- `document.data()` returns the whole value as new plain dicts, lists and scalars. Map keys are text or
  numbers, as written.
- `document.place(*key_path)` returns the place where a value is written.
- `document.part(*key_path)` returns a value as a `Document` of its own. Its places keep the lines and columns
  of the file, while their key paths start at the part.

`build_model` accepts a document or a part, so a tool can keep a model inside its own file and still get
refusals that point at the lines of that file. The model keeps the parsed bytes among its `sources`. This
matters if the file holds something private: a model built from a part, its stored file and a pickled part all
carry the whole original input, with its comments and other sections.

The reader does not know which keys a tool expects. The tool checks them itself and can report a fault in the
same form with `Refused((Refusal(rule, message, (document.place(*key_path),)),))`.

```yaml
# bundle.yaml
model:
  network:
    nodes: {a: {}, b: {}}
    links:
      ab: {ends: [a, c], capacity: 10}
attachments:
  - geography: {file: metro.yaml}
```

```yaml
# twice.yaml
model:
  network:
    links:
      ab: {ends: [a, b], capacity: 11, capacity: 0}
```

```python
from pathlib import Path

from netlab_model import Index, Refused, build_model, read_document

document = read_document(Path("bundle.yaml").read_bytes(), name="bundle.yaml")
print(document.data()["attachments"])
print(document.place("attachments", Index(0), "geography", "file"))
twice = Path("twice.yaml").read_text(encoding="utf-8")
for call in (lambda: build_model(document.part("model")), lambda: read_document(twice, name="twice.yaml")):
    try:
        call()
    except Refused as error:
        print(error)
```

```text
[{'geography': {'file': 'metro.yaml'}}]
bundle.yaml:8:23
link 'ab' end: 'c' names no record (bundle.yaml:6:22)
duplicate YAML key 'capacity' (twice.yaml:5:36, twice.yaml:5:50)
```

## Asking a question

`ask(model, name)` builds a `Request` for a question. For a model of static questions,
`ngraph run MODEL.yaml` solves them in dependency order and writes `MODEL.answers.json` for `MODEL.yaml`.
Use `--results -` to send JSON to standard output.
From Python, pass a request with `solver == "netgraph"`, a recorded-table replay included, to
`ngraph.frontend.run(request, outputs=...)`. `attach(model, request, result)` checks that the result belongs to
the request.

`question_dependencies(model)` maps each question's canonical address to its direct references. A question
with no references has an empty tuple. For example, a placement `fit` that writes `scale: supported` has the
entry `"fit": ("supported",)`. Ask and attach `supported` first, then pass its answer to
`ask(model, "fit", answers=...)`.

`question_order(model, names=())` returns the canonical addresses to pass to `ask`, in the order they must
run. With no names it orders all questions. Otherwise it includes the selected questions and the questions
whose answers they need, each once. Of those ready to run, the earliest typed address comes first.
Unknown addresses and question groups are refused.
For `fit` with `scale: most`, first ask and attach `most`, then pass its answer to
`ask(model, "fit", answers={"most": answer})`. The answer must come from the grid that `most` states, its
`resolution` and `up_to`; an answer searched on another grid is refused at `fit`'s `scale`, so ask `most` again on that grid.
A placement `kept` with `forwarding: {from: healthy}` reads no answer from `healthy`.
Only the `max_scale` question that supplies their shared scale must run before `kept`. The consumer uses
the producer's recipe, not its stored answer, and installs the forwarding on the target plan state's base
before the target's failures.

Set the worker budget with `frontend.run(request, workers=n)` or `ngraph run MODEL.yaml --workers 2`. A maximum scale
question's grid is its `resolution` and `up_to` fields, read from `Request.scale_resolution` and
`Request.scale_up_to`. The model states no worker budget or output flags. Drawn studies keep the first draw behind each case without a retention option.

A question's seed is part of the model. `model.with_seed(name, 4)` returns a model in which the drawn question `name`
draws with seed 4: the value is written where the question's seed is written, in its file, a rule or the read of a
named value, and `write_model` writes it. Only the seed changes: the written `iterations` stay, and the answer
states the seed it drew with. An exact question or a group, a seed whose value other fields also read (as a
value of `expand`), a question or a rule's `set` written whole as a named value, a Boolean, a negative number
and anything other than a whole number are refused at the place that stops the change. A study repeated with several seeds is several
models, one effective document each. A time run's process faults draw with the seed of its study.

`with_seed` can reuse the network for a seed written directly on a plain question. `with_vars` can
reuse it when the changed numeric values supply only such seeds or grid resolutions. Both calls
check the replacement in the same model language. Edits through libraries, indexed declarations,
templates, or other consumers of the changed value go through model assembly. The first edit after
`load_model` also goes through assembly.

`ask(model, name, base=state)` asks a static question on a time run's state, for a simulator's gate. `state`
is the `EffectiveTimeCase` that `TimeCaseResolver.resolve` gave for the run's active causes and tasks, with
the candidate task. The request has one plan state, the base's drains. The question's failures are resolved
together with the base's causes, and its cases are numbered by their causes as
[Time questions](language.md#maintenance-in-time) describe. Case 0 reads the base alone. A question without
failures has that one case. A drawn question draws apart from every run, also from one with its own seed: see
[exact and drawn studies](language.md#10-failures-and-maintenance). The question's bounds and quantum are unchanged. The base is an input of the call
because a run's state exists only while a simulator runs. A base belongs to the model it was resolved on: its
rows number that model's nodes, links and physical records, so `ask` accepts it on a model equal to that one
(`==`, such as the same file read again) and refuses it on any other before reading its rows. Only the empty
state fits every model. The base has the capacities of the moment, but no attributes that campaigns set: the question
reads those of the start, and the time question refuses a gate whose answer could depend on it.
A time question, a question that writes
`maintenance`, `forwarding.from` or `scale` from another question, a base from another model, a base whose rows
differ from its causes, and anything other than an `EffectiveTimeCase` are refused. Two bases with equal rows, drains and capacities compare equal,
but requests on them differ when their causes differ. A based answer is gate evidence for
`gate_violations` and `gate_refusal_reason` below; `project_answers` refuses it.

| `Answer` field | Holds |
| --- | --- |
| `question` | the question's address |
| `view_digest`, `document_digest` | the network-and-domains digest, and the SHA-256 of the UTF-8 bytes from `write_model(model)`, both prefixed with `sha256:` |
| `rate_unit` | the unit of every rate in the answer (`Gb/s` unless the model says otherwise) |
| `load_basis` | `traffic`, measured on the same basis as the model's rates |
| `q` | the quantum used to count traffic |
| `request`, `evidence` | the attached request and any question-wide solver evidence |
| `studies` | static `Study` or timed `TimeStudy` records in request order. Each plan state has one per named failure record or one unnamed study |
| `verdict` | `held` or `violated` for a bounded question; `None` if no bounds |
| `violating` | every violation, in plan state, study, case and bound order; empty if none |
| `scalar` | the least maximum among the limited eligible cases of a `max_scale` question, or `None` if an eligible case has no feasible factor. A case in which every multiple fits without `up_to` is omitted from the minimum |
| `native` | optional solver-specific data. Use the attached studies for per-case readings |
| `producer`, `table` | a replay's tables' producer, and the name of the table when one table is selected |

A time request has `solver == "netlab-sim"` and `time` holding the horizon, model time unit, outages,
processes, timed plans and the question's `quiet_time`. Each request study lists `time_runs` with its initial causes and exact weight or
draw count. Iterate an occurrence's `process_faults` for the process intervals. The runner combines active
faults, tasks under way and drained groups with `TimeCaseResolver.resolve`. `on_base(base, faults)` resolves added
faults together with all that is down in the base. It takes the fault, never a bare cause, and refuses a fault of
another model as `resolve` does.

`time.health` holds the model's [health policies](language.md#health-policies), `time.groups` the groups of all of
them, and `time.limits` the [limits](language.md#limits-on-unavailable-elements) of all domains. Policies name groups,
and the limits they respect, by position. The resolver answers what a runner needs to know at each instant. `tasks`
pairs each task under way with the position of its phase, `drains` each drained group with the position of its phase:

| Call | Returns |
| --- | --- |
| `resolve(active, tasks=, drains=, capacities=)` | the `EffectiveTimeCase`: what is down and dropped, tasks in a `down` phase included, what is drained, and in `capacities` the links that no longer have the capacity of the model. Pass the rows of links in pairs with the capacity they have now |
| `broken(active, tasks)` | for each of `time.groups`, a tuple of `Breach(bound, index, value, limit)`, empty when healthy. `index` is the item of the bound's list |
| `usage(active, tasks, drains)` | for each of `time.limits`, how many elements use it |
| `touched(task, active, tasks)` | positions of the groups with a member that the task takes and that neither the active faults nor the other `tasks` under way have taken |
| `failed(task, active)` | whether failures already take down or drop all that the task works on, so that a gate is not asked about it |
| `unmet(task, active, tasks, replacing=)` | the `Breach` records of the plan's own `require` if the task started now. `min_up` leaves out the faults in `replacing`, those of a value that waiting work replaces |

A task or a drained group takes all that would be down if its element were, whatever the phase.
`TimedFault.known_from` is the instant from which the runner may use the fault's `start` and `end` in a forecast. `None`
means that it was not announced: its end is unknown until it comes. An `end` at the horizon promises no repair.

Each `TimedTask` and `TimedFault` the module produces carries in `model` the identity of the model it came from,
the digest that model equality uses. `resolve` refuses, with a `ValueError` naming its position, a task, active
fault or group from another model or made by hand, before it reads any row; `ask` refuses such a base at
the question. A time run and the time request carry the same identity in `model`. `TimedRun.process_faults(model,
time)` and the time request's `detection_time`, `fib_update_time` and `spf_delay` read rows of the `model` they are
given, so they refuse, with a `ValueError` naming the call and whether the run or the time request is foreign, a
model other than the one both came from, or a run or time request made by hand, before reading any row. `attach`
and `project_answers` check a time request's own `time` and planned runs the same way before reading any row, naming
the study and run. A model with another seed is another model: its
runs draw other histories. A model read again from the same document has the same identity, so its events, runs
and time requests are accepted.
`case_capacities(model, network, case.failures.circuits, case.capacities)`, with the `network` of the request or
`resolved_network(model)`, gives the capacity of the wires that are partially cut
or that work gave [another capacity](language.md#capacity-in-a-campaign): for each link row a pair, from the link's
`a` end and from its `b` end. All others have that of `request.network`. A
question asked with `base=` has the capacities of the base in its `network` already, so leave them out there.
`open_capacities(model, network, failures, q, drained=drains.exclude, capacities=capacities)`, with the values of such
a case or with the rows of a static one, gives instead what each link leaves to traffic: a pair for each of
`network.link_rows`, in whole units of the quantum `q`, and zero for a direction that is down, drained hard or drops
its traffic. `max_utilization` is judged by it, and `fullest` in a placement counts it in units of `q`. An open
direction with less than one unit is refused.
The module does not decide when a task starts, how routing reacts or how much service is lost.

A request hands capacities, demand rates and numeric forwarding options to solvers as exact model numbers.
The default relative precision is exactly 1/1000.

## A study

A study holds the cases of one plan state. Case 0 is the study's starting condition. A replay of a single table can
start with the failures recorded in its capture. Successive cases apply the study's failures on top. The question's
studies follow plan-state order. Use non-Boolean integer case indices. Python and NumPy integers both work.

| `Study` member | Gives |
| --- | --- |
| `name`, `kind` | the failure record's name (`None` for an unnamed study); `exact` or `drawn` |
| `state` | the qualified task identities of the maintenance state, in order; empty when no task is active. A task of a plan whose phases have different effects ends with `soft`, `hard` or `down` |
| `context(case)` | the two model digests, question, state, study name and case index |
| `drained` | the state's `soft` and `hard` targets, as node rows, link rows and sending directions. A soft node drain lists the node in `soft.nodes`. For computed forwarding, its routing policy also applies to the node's outgoing directions, and the request state carries the address action in `prefix_metric` or `last_resort.nodes`. See [Drain in Domains and routing](language.md#8-domains-and-routing) for which routings use it |
| `cases` | `Cases` holds nodes, links and directions down (`nodes`, `links`, `edges`) or dropped (`drop_nodes`, `drop_links`, `drop_edges`). Nodes and wires are relations; directions are pairs of link row and sending-node row. `circuits` lists each case's (link row, carrier row, count down); `causes` lists each case's distinct picks as (effect, (failure address, element kind, element row)), with a direction in place of the row after `from`. `cause_labels(model, causes)` names them. `chances` is exact; `occurrences` and first-draw `traces` are kept for draws. |
| `chances` | an exact `Fraction` a case, for an exact study; `None` for a drawn one |
| `occurrences` | how often each case was drawn, for a drawn study |
| `failure(case)` | `ForwardingFailure` with the failure's `kind`, `message` and `in_source` (true where the question's forwarding failed on the case before the failures), or `None` |
| `value("scale", case)` | a `max_scale` case's exact, dimensionless factor, or `None` if no multiple fits or every multiple fits without `up_to`. The latter case has stop reason `unbounded` |
| `value(name, case, *, scope=None, as_float=False)` | one exact amount per demand (or pair) in the rate unit. With `scope`, the total for that scope |
| `account(name)` | `declared`, `resolved` or `discarded`, one exact amount a demand, the same in every case |
| `discard_reasons` | a demand's reason for a discarded rate: `self_pair`, `filtered`, or `None` |
| `pairs` | a `max_flow`'s (sources, destinations) pairs, or a replay's in leaf order |
| `output(name, case)` | optional output for that case |
| `search(case)` | how a scale search reached the scale of a case, a `ScaleSearch` with `stop_reason`, `bound` and `history`; `None` for a case that has no answer |
| `scopes` | forwarding scopes, keyed by `("domain", name)` or `("mesh", "domain/mesh")`, in typed address order |
| `scope_of` | each demand position’s index in `scopes` |
| `loads(case, rows, *, pair=None, scope=None, basis="traffic")` | one map per forwarding link row, keyed by the sending node row. Pick a capacity pair by index or read a placement's loads for one scope or the whole placement. For a `max_scale` they are those at the scale of the case, and a case without a scale is refused |
| `load_rows(case, rows, *, scope=None, basis="traffic")` | a placement's directed load rows, including their context, scope, link record address and both concrete ends |
| `loaded(case)` | a replay's nonzero loads by sending direction, largest first |
| `leaves`, `leaf_value(name, case)` | a computed or replayed placement's resolved leaf identities and exact quantities, in request-tree order. This includes leaves with zero offer and excludes discarded branches |
| `delivery(case)` | a placement's delivery rows, with their context and whole counts in units of `q` |
| `table(case)` | a replay's recorded table for that case |

`value` gives exact amounts: an `int`, or a `Fraction` where the amount is not whole, always a whole number of `q`;
`as_float=True` gives floats. A failed case has no quantities. Read `failure(case)` for its diagnostic.

Optional outputs include `residual`, `edge_reservations`, `saturated_boundary_edges`, `min_cut`,
`cost_distribution`, `delay_distribution`, `plan`, `by_tunnel`, `by_source` and `drops_by_edge`. Ask for the mesh plan, individual
tunnels, source traffic or edge drops with the corresponding flag on `Outputs` passed to
`frontend.run(request, outputs=...)`. Use hyphens in CLI flags, for example `--by-tunnel` for `by_tunnel`. For directional
loads, set `loads` and read `Study.loads`. Residuals and reservations give a `DenseReading`
in units of q. Its array has one column per forwarding link in `RequestNetwork.link_rows` order. A holder
has no column. Pass a cut's `DirectedEdge.link` to `reading.link(row)` to get both directions. Pool
ingress appears separately in `reading.ingress` and in cut and boundary edge lists.

A maximum-flow question has one residual or reservation reading per pair, in an `OutputRow`. Variable-length
outputs also give `OutputRow` records with their position and expansion. Use `Study.output` to read the typed value for a selected case.

`None` means there is no output for the requested slot. A requested row that has no applicable value carries
`OutputUnavailable` with a reason. An applicable cut with no edges is `MinCut(())`. A forwarding failure is
available as `ForwardingFailure` through `failure`; an output read for a failed case also returns the failure when
that output is available for the study. NetGraph publishes requested outputs for each case.

A one-direction cut keeps the wire row and the sending node row together in `cases.edges[case]`.
It leaves the opposite direction in service and does not add the wire to `cases.links`. In an attached
answer, `Study.loads` returns the corresponding node-keyed map for each requested wire, including
zero at an end that sent nothing. When a record makes several wires, keep the wire row as part of
the key. The record address and sending node alone can refer to more than one load.

```yaml
# directional-cut.yaml
network:
  nodes: {a: {}, b: {}}
  links: {ab: {ends: [b, a], capacity: {a: 7, b: 3}}}
domains: {net: {nodes: "**", forwarding: {routing: shortest_paths}}}
demands:
  trip: {source: a, destination: b, rate: 7}
failures:
  a-out: {links: ab, from: a}
questions:
  trip: {type: placement, demands: trip, failures: a-out}
```

```python
from netlab_model import ask, read_model

model = read_model("directional-cut.yaml")
(study,) = ask(model, "trip").studies
for case, edges in enumerate(study.cases.edges):
    print(case, [(model.links.identity(wire), model.nodes.address([sender])[0]) for wire, sender in edges])
```

```text
0 []
1 [('ab (a, b)', 'a')]
```

### The action of one failure cause

Use one `FailureEffects` instance per model. For the directional cut above,
`effects = FailureEffects(model)` and
`cut, = effects.choices("trip", "a-out")` give one `FailureChoice`.
Its `cause` is the record used in an answer, its `section` and `row` locate
the selected element, and `cut.action.links` holds one entry
`("ab", "a", "b", 1, 0)`. All capacity from a is lost. Capacity from b stays available.

- `effects.resolve(cause, expand_groups=effects.expands(study))` computes the
  action of a cause from an answer in isolation. Use the default
  `expand_groups=False` for a fixed outage. An unknown target returns `None`.
  A known target that Model refuses on its own has an empty action with
  `resolved=False`. For example, a partial circuit drop may require a simultaneous
  outage of the entire wire. A cause with no network consequences has
  `resolved=True` and empty rows.
- `effects.choices(question, study)` yields each possible cause once, including
  those absent from the sample. Both arguments are addresses. Adding
  `like=cause` restricts the result to the same failure rule, effect and action.
  For an empty action only the same cause qualifies. An unknown question or
  study gives no choices.
- Use `include_zero=True` to enumerate the declared pools of active modes,
  including elements with zero selection weight and rules with zero
  probability or count. Modes with zero weight stay excluded. This option
  also works with `like` and leaves the study and its probabilities unchanged.
- `effects.shared(elements, expand_groups=False)` says what fails when several
  elements fail at the same time, before the nodes and links that stand on the
  physical ones. Each element is a pair of a section, one of `nodes`, `links`,
  `physical` and `domains`, and a row that the section has. The
  `SharedFailure` has `members`, the rows of each section that fail through
  domains, and `physical`, every physical row that then fails. A holder of
  carriers fails with the last of them, so `partial` gives each holder that
  loses only some, with all of its carriers. Ask with all failed elements at
  once: the answers for each alone do not add up.

A `FailureAction` compares and hashes by `effect` (down or drop), `nodes`
(sorted addresses) and `links` (sorted tuples of link address, two node
addresses in lexical order and the lost fractions from those nodes).
Each fraction is a `Fraction` between zero and one. Complete sets of siblings
with identical losses collapse to their holder, recursively. Two models can
therefore agree on a whole loss even if their holders contain different
numbers of devices or wires.

For the original rows, read `node_rows` and `wire_rows` on the action. Each
wire tuple gives the forwarding link row and the lost fractions in
`end_a`, `end_b` order. `effects.ends(row)` returns those node rows and
`effects.capacities(row)` returns the effective capacities in that same order.
Use the case itself for simultaneous failures, whose consequences can overlap.

## The tables of an answer

Readings share one case context. It identifies the model by both digests, then names the question, maintenance
state, study and case index. A row can be carried apart from the answer and still identifies the same case.

| Table | Key within the case | Values |
| --- | --- | --- |
| Delivery | demand position, expansion, source group, destination group | offered, delivered, excused and applicable loss or admission counts, in whole units of `q` |
| Loads | scope, link record and sending node; also the receiving node if the record makes several wires | carried amount in the model's traffic units |
| Capacity | pair of source and destination groups | maximum flow |
| Scale | no further key | exact scale factor on the question's grid, or no factor if none fits or every multiple fits. Why the search stopped, its bound and the factors it tried (`stop_reason`, `bound`, `history`) are in the engine's result for that case. |
| Verdict | question, with one row per broken bound and its case context | bound, demand scope or direction, value and limit |

Two demands with the same ends keep their own leaves. A demand's amounts sum its leaves. A forwarding scope
sums its own demands, and the whole placement's load on a direction sums every mesh and every domain forwarding
there. The reverse direction is a different reading, not part of that sum.

**Units.** The answer names the rate unit, `q` and the load basis `"traffic"`. A stored count of 840 at
`q = 1/4` reads as 210 in the model's rate unit. `basis="wire"` is refused with `missing-fact` because
the packet and overhead facts needed to count headers on the line are not stated. Utilization divides load
by capacity in the same basis and direction.

**What a run keeps.** NetGraph keeps delivery by leaf and the verdict witness, including the fullest direction of a
broken utilization bound. Ask the run for `loads` to retain each scope's directed loads, for a scale search those at
each scale it found. Ask for `edge_flows` to retain individual flow contributions. Retaining more does not change
delivery or the verdict. Zero carried on a kept direction is a measured value, not an omitted reading or a failed
case.

**Comparing variants.** Match elements by their names, including the concrete ends of a multiwire record. An
element present in only one variant is only in the old or the new model. A recorded forwarding table is bound
to the network and domains that produced it. A changed network, including a rename, refuses that table.

```yaml
# answer-tables.yaml
units: {resolution: 0.25}
network:
  nodes: {s: {}, t: {}}
  links: {st: {ends: [t, s], capacity: 250}}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands: {d: {source: s, destination: t, rate: 210}}
questions: {fit: {type: placement, demands: d, forwarding: {table: saved}}}
```

```python
from netlab_model import ask, attach, build_results, read_model, view_digest
from ngraph import Outputs
from ngraph.frontend import run

model = read_model("answer-tables.yaml")
record = {
    "model": {"digest": view_digest(model)},
    "forwarding": [
        {"node": "s", "domain": "net", "destination": "t", "next_hops": [{"link": "st"}]},
        {"node": "t", "domain": "net", "destination": "t", "action": "receive"},
    ],
}
saved = build_results({"results": {"saved": record}})
request = ask(model, "fit", results=saved)
(study,) = attach(model, request, run(request, outputs=Outputs(loads=True))).studies
(row,) = study.delivery(0)
print(row.context.case, row.demand, row.units["delivered"], row.q)
for load in study.load_rows(0, model.links.rows(["st"]), scope=("domain", "net")):
    print(load.link, load.from_, load.value, load.rate_unit, load.basis, load.context == row.context)
```

```text
0 d 840 1/4
st s 210 Gb/s traffic True
st t 0 Gb/s traffic True
```

## Quantities, by question type

**Computed placement.** Read these quantities per demand in the rate unit with `value(name, case)`.
[Recorded tables](language.md#15-recorded-forwarding-tables) also distinguish admission from delivery.

| Quantity | Means |
| --- | --- |
| `offered` | the rounded offer after splitting and removing discarded and excused shares |
| `delivered` | what reaches the targets |
| `lost_capacity` | traffic lost to insufficient capacity |
| `lost_path` | traffic lost to missing paths or to a `drop` failure |
| `excused` | the share of a demand whose own end failed in this case |

For a computed placement, `delivered + lost_capacity + lost_path` equals `offered`.
`account` gives rates before rounding, the same in every case. `declared` includes the applicable scales,
`resolved` is the share assigned to the roster, and `discarded` is the rest. Reasons include `self_pair`
for a leaf to itself and `filtered` where grouping leaves no pair. At `q = 1`, a demand of `0.375` with one
live source and one distinct live destination has `resolved = 3/8` and `offered = 1`.
For a computed placement, request loads with `run(request, outputs=Outputs(loads=True))` or `ngraph run MODEL.yaml --loads`.
`loads` gives them for the model's link rows in the caller's order.

A computed placement with no path permitted by the demand's exclusion reads `lost_path`. Replaying an
installation with `forwarding.from` keeps the install-time cause of what it could not place. The share left
unplaced is counted once, as `lost_path` if no permitted route was available or `lost_capacity` if there was
no capacity. A target case can add delivery losses to either quantity.

```yaml
# placement.yaml
network:
  nodes: {A: {}, B: {}, C: {}}
  links:
    ab-small: {ends: [A, B], capacity: 4}
    ab-large: {ends: [A, B], capacity: 6}
    bc: {ends: [B, C], capacity: 8}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands:
  ac: {source: A, destination: C, rate: 9}
  aa: {source: A, destination: A, rate: 1}
questions:
  fit: {type: placement, demands: [ac, aa]}
```

```python
from netlab_model import ask, read_model

model = read_model("placement.yaml")
request = ask(model, "fit")
print(model.demands.address(request.demands.rows))
print(request.pairs.demand_units(1), request.pairs.reasons)
for leaf in request.leaves:
    print(
        leaf.demand, leaf.expansion, model.nodes.address(leaf.source), model.nodes.address(leaf.destination)
    )
print(model.links.address(request.network.link_rows))
```

```text
['aa', 'ac']
(1, 9) ('self_pair', None)
1 0 ['A'] ['C']
['ab-large', 'ab-small', 'bc']
```

At `q = 1` the declared rates are 1 and 9 units. The request marks the first demand as a self-pair, so it
asks for no traffic. The second asks for 9 units. Run `ngraph run placement.yaml --loads` to get the placement
and its directed loads.

**Maximum flow.** `value("flow", case)` gives one exact amount for each pair of `study.pairs`.
Each branch gives one pair of pooled ends under `mode: combine` or one pair per source and target leaf under
`pairwise`. The grouping modes in [part 11](language.md#11-questions) choose the branches.

**Maximum scale.** NetGraph searches each case separately. `study.value("scale", case)` reads the largest whole
multiple of the question's `resolution`, at most its `up_to`, at which the demands fit in that case. `attach` refuses
a factor off that grid or above `up_to`. `answer.scalar` is the least of the factors in the base and the positive-chance or
drawn cases in every plan state. It is `None` if any eligible case has no feasible factor. For a finite maximum,
the case's scale is its greatest feasible probe. A case with stop reason `unbounded` has no greatest feasible
probe and imposes no limit. If all judged cases are unbounded, give `up_to`.

**A bound.** `max_loss` compares the sum of `offered - delivered` for the whole placement or for the demands
each entry of its list selects. `max_loss_ratio` divides that sum by their `offered`, and holds where nothing is offered.
Excused traffic is not offered. `max_excused` compares the sum of `excused` over the same demands. `max_utilization` compares the fullest direction of
the whole placement in the case. Its load and capacity are both counted in units of q, with the capacity rounded
down. Directions with exactly zero capacity are omitted. A positive capacity below one unit, such as 0.9 at q=1,
refuses the whole question, even when only one case has that capacity. Use a finer fixed resolution. `auto` may help
but does not adapt to individual cases. If a cut is refused at `auto`, use a finer fixed resolution or reduce
`precision` to choose a smaller quantum. Among equally full directions, take the first in typed model-address order.

Every plan state's base counts regardless of its chance or draw count. A failure case counts if its chance is positive
in an exact study or its draw count is positive in a drawn study. Equality meets a bound. Every break gives a
`Violation` with the plan `state`, `study`, `case`,
`bound`, `key` (the place of the limit in its written list, or `None` for a single number), `edge` (fullest link row and sending node row or `None`), `value`
and `limit`. Within a case `max_loss` is checked first, then `max_loss_ratio`, `max_excused`, utilization and delay, each
list in its written order. The run
does not have to retain public load tables to keep the verdict and these rows.

A verdict judges the successful placements in the eligible cases. If forwarding fails in an eligible case,
`attach` raises `BoundRefused` with rule `engine-refused` and the case's diagnostic. Read successful cases
through its `studies`. A `max_scale` answer needs every eligible case in the same way: a failed case leaves
the largest scale unknown, and `attach` raises `BoundRefused` instead of publishing one. A case whose search
could not finish fails with kind `search`. Try `up_to` or a coarser
`resolution`. A failed case has no loss reading. For example, a measured loss of 72 at a limit of 60
violates the bound and a measured loss of 48 holds.

For a [delay bound](language.md#delay-bound), `study.delay_within(case)` gives one `DelayWithin` or
`DelayRefusal` per group in request order. `DelayWithin` gives the group's `key`, delay `limit`, and the
`within`, `delivered` and `offered` counts in whole units of q. Its exact `share` is `within / offered`, or
`None` when nothing was offered. The method returns `None` when the case has no delay reading. A refusal of
a count in a judged case also raises `BoundRefused`, naming the demand and the reason.

In the [New York–Chicago example](../tests/data/delay-bound.yaml), the retained counts for case 5 are 40 within,
80 delivered and 80 offered. The two paths delivered 40 each, at 6.8 and 12.5 ms. The limit of 10 ms and
percentile of 95 give a violation with `value = 1/2` and `limit = 1/20`.

**Cost.** `model_cost(model)` returns a `Cost` without asking a question.

| `Cost` member | Holds |
| --- | --- |
| `capex`, `power`, `power_max` | exact totals |
| `rows` | one `CostRow` per node path and a root row |
| `installed` | equipment as `Installed(node, link, component, count, bom_count, by, exclusive)` |
| `apart` | optics at nodes without platforms as `Apart(link, node, component, count, capex, power, power_max, reason)`, outside the totals |
| `physical` | each priced physical element as `PhysicalPrice(element, component, length, capex)` |
| `parts` | the exact totals divided into `CostPart(kind, address, capex, power, power_max)`: `platforms` without an address, `optics` per link and `physical` per element |

A `CostRow` holds `level`, `path` (`''` at the root), and six exact amounts: `platform_capex`, `platform_power`,
`platform_power_max`, `optics_capex`, `optics_power`, and `optics_power_max`. The money unit is the one the prices
are written in, and power is in watts. A price per length uses the model's length unit. The call refuses missing
prices, powers or required lengths with `missing-fact`. The [worked example](language.md#13-equipment-and-cost)
shows a complete inventory.

**A replayed table.** Every leaf and demand reports `offered`, `delivered` and `excused`. A controlled capture also
reports `admitted` and `unadmitted`. After injection, `dropped` gives the total downstream loss, split into
`lost_capacity` and `lost_path`. Four units admitted at capture may deliver zero on a later break.
An excluded hop is a refusal, not a replay loss. If a valid table drops at the source, a share not admitted
in the capture is `unadmitted`, not `lost_path`. Under admission `none` it is sent and the drop is `lost_path`.
A bound on loss compares offered with delivered. Read the applicable quantities with `leaf_value` in
request-tree order, even when the table replay evaluated them in a different order.
`loaded(case)` lists carrying directions as (link row, sending node row, load, capacity),
most loaded first. Capacity here is the request's capacity before case-specific circuit losses.
The [replay example](language.md#15-recorded-forwarding-tables) shows one such answer.

## For solver front ends

`resolved_network(model)` returns the resolved `RequestNetwork` described below.
`model_cost(model)` returns one set of exact totals for the installed equipment. A question's maintenance
state does not change the inventory. Both calls work on a model without questions.

`network.bind_loads(loads)` on a `RequestNetwork` resolves which link directions a time study records. `False`
selects nothing and gives `None`. `True` selects both sides of every wire. A tuple of link addresses selects both
sides of every wire at each address. Write an address exactly as `model.links.addresses` gives it, with the index
of a counted member. The call returns a one-element tuple `(roster,)`. A `LoadRoster(scope, directions)`, whose `record()` is its form in an answers document, holds
the routing domain as `("domain", address)`, and each `LoadDirection(link, from_, to)` in address order. The call
refuses a selection it cannot resolve to distinct wires, and a network without a single routing domain that holds
every router.

Read `Request` from `ask`, dispatch on `solver` and return a `Result` with the identical `token`. Answer
inside `with request.answering():`, so that a `Refused` the solver raises names the request's question and base
for gate evidence. `attach` consumes that result and the original model and request. Model rows are zero-based identifiers
into the model's tables. Positions are zero-based offsets in a request or a study's roster. Keep the order
of both kinds of identifiers when translating to and from the solver.

| Record | Fields and axes |
| --- | --- |
| `Request` | `token`, `model`, `question`, `type`, `solver`, `network`, `demands`, `forwarding_models`, `studies`, `states` and `flows` identify the work. `scope_keys` names the domain or mesh of each of `forwarding_models` in their order, while `Study.scopes` puts domains before meshes and each kind in address order. `forwarding` is computed by each case when unspecified, an optimizing controller for capacity, an `InstalledBefore` producer recipe, or a recorded table operand. `states` gives the plan's task identities and engine actions. `exclude` and `last_resort` each name node, link and direction rows. `last_resort.nodes` marks the nodes' addresses. `metric` gives (link row, sending node row, metric in force). `prefix_metric` gives (node row, added metric) in node row order. Under `bgp`, `as_path_prepend` gives (node row, N) for a drained node and `link_as_path_prepend` gives (link row, node row, N) for each end that repeats its AS number N more times on that link; a link inside an AS appears in `metric` instead. `scale_from` names prior scale answers and `scale` is the exact multiplier. A `max_scale` request's `scale_resolution` is its exact step and `scale_up_to` its exact bound or `None`; both are `None` for another question. `bgp` is the `BgpPlan` of a time question that computes `bgp`, otherwise `None`. `max_loss` is a rate-unit amount or a tuple of `DemandBound` records, one per entry of the written list. `max_utilization` is a capacity ratio. `pairs` gives the replay's roster and `replays` the recorded-table plan, one tuple per study aligned with its cases and empty for any other question. `for_case(study, case)` returns a placement or scale request that keeps only that static case and the healthy one, to measure it again. A request has no output flags or cost input. |
| `RequestNetwork` | `link_rows` gives forwarding link rows. `a` and `b` are their node rows. `capacity` (rate unit), `metric` (declared integer routing metric) and `delay` (exact one-way propagation time) each hold `from_a` and `from_b` aligned with those senders. `leaves` gives leaf node rows. `units` gives the rate scale and the one time unit. `routing_domains` gives router rows and effective transit per domain. `node_local_repair` and `node_switchover` give the stated flags by model node row, or `None` where unwritten. A solver refuses with `missing-fact`, naming the node and fact, if the answer depends on an unwritten flag. |
| `ForwardingModel.routing` | In static computation, `open_r` uses equal shortest paths with both directions already set to the larger cost in `network.metric` and in each state's overrides. If either capacity is zero, every state excludes the link in `state.exclude.links` and the capacity columns keep their original values. For recomputed routes, a directional `down` puts both directions in `cases.edges`. Causes retain the selected direction. There is no extra `prefix_metric`. In time questions, `open_r` gives each link-state agent its own directional metrics. Under `bgp`, `options["igp"]` selects `open_r` or `shortest_paths` when an IGP is present. Read written timer overrides with `request.time.open_r_timers(model, domain)` in model time units. |
| `BgpPlan` | What the network runs under `routing: bgp` with nothing failed, checked by `ask`. `domain` is the domain row. `asn` gives each node row its AS number. `sessions` is a `BgpSessions`. `igp_links` are the link rows inside an AS, the only ones the IGP uses. `drain_asn` is a private AS number that no node has, for the paths a drained router sends inside its AS. `decision_delay` and `spf_delay` are in model time units; `spf_delay` is `None` without an `igp`. |
| `TunnelController` | `Request.controller` of a time question that uses a mesh, otherwise `None`. `domain` is the domain row and `forwarding` its own `ForwardingModel`, which `bgp` also follows. `period`, `delay` and `phase` are in model time units: between two reads, from a read until the routers have the tunnels, and from zero to the first read. `mode` says how the question chose the phase: `worst` is a whole period and the default, `mean` half a period, `given` a number. A run writes `record()` as `run.controller`. |
| `TopologyEdge`, `TunnelOffer`, `Tunnel` | What a simulator and a tunnel placer exchange at each read. A `TopologyEdge` is one direction the controller knows: link row `link`, sending node row `from_`, `metric` and `capacity`. A `TunnelOffer` is the `rate` that node row `head` sends into `mesh` toward node row `tail`; zero still asks for tunnels. A `Tunnel` is a strict path of that triple, its `links` in order from the head, with an integer `weight`. `mesh` is the name in its domain. |
| `BgpSessions` | Three read-only arrays of one length, one position per session. `link` is the link row of an eBGP session between the ports of its ends, `a` and `b`, as `RequestNetwork` orders them. It is -1 for an iBGP session between the loopbacks of node rows `a` < `b`. The eBGP sessions come first, in the order of `RequestNetwork.link_rows`. |
| `RequestUnits` | `rate` names the rate unit, `resolution` is q in that unit or `"auto"`, and `precision` is the relative precision target for choosing q. `time` is `s` or `ms` and applies to all delays. |
| `RequestDemands` | Model rows `rows` are ordered by priority then by address. `source` and `destination` relate each demand position to node rows. `forwarding` indexes `Request.forwarding_models`. `scale` is the exact product of stated scales on the demand and its sets, with the `mean` of a drawn one. `drawn_scales` lists each record with a drawn scale as `DrawnScale(address, sigma)`, and `drawn_by` gives for each demand position the indices of those that multiply it; it is empty without drawn demand. `drawn_range` gives for each demand position its smallest and largest factor over every case. Each label tuple follows its end’s rows. The required `exclude` tuple gives one resolved `ActionTargets` per demand position. |
| `Request.demand_trees` | One healthy tree per row of `RequestDemands`. A `DemandFlow` gives source and target model rows and its branch. The engine front end uses a shared head only for optimized sources of a counted centralized TE mesh. Each flow supplies its own endpoints for transit. A `DemandSplit` divides whole units over its ordered children. A `DemandUnplaced` accounts for the share under its reason. |
| `Request.leaves` | Delivery keys, in request-tree order. Each `Leaf(demand, expansion, source, destination)` identifies a demand position, its zero-based leaf expansion and both groups of model node rows. |
| `ForwardingModel` | The carrying domain row `domain` and optional local mesh name `mesh`, `routing`, `options`, `admission`, and mesh `count` and `up_to`. `options` has each field that the routing reads, with its default if it is not written. A field without a default is there only if it is written. `routes`, `supports`, `weights` and `forwarding_groups` use local names. A `DirectedLink` holds a model link row and the sending node row `from_`. A route gives nodes, links or a support name, with `head` only where needed. `wcmp_controller` gives scope and the two selected device sets. `place(path)` gives the written field’s place. |
| `RequestStudy` and `Cases` | `name`, `kind`, `iterations`, `seed`, `cases` and `state` identify the study, its settings, its materialized cases and its position in `Request.states`. With [drawn demand](language.md#uncertain-demand) every draw is a case after case 0, and `demand_factors` gives for each case the factor of each of `demands.drawn_scales`, 1 in case 0. `Request.case_amounts(study, case)` gives the exact offers of the case, before exclusions and rounding. In a time question every draw is a run instead: the factors follow `time_runs`, and `Request.run_amounts(study, run)` gives the offers. `Request.offer_range()` gives the smallest and largest offer of each demand over every case or run of the question. `Request.for_case` keeps this range, so a solver that chooses its quantum from it measures one case in the units of the whole question. `Cases` contains the failure consequences and causes described under [A study](#a-study). |
| `FlowRequest` | `source` and `destination` are model node rows. `mode` is `combine` or `pairwise`. With grouping, `pairs` gives the ordered pairs of source and destination row tuples; otherwise it is `None`. The required `exclude: ActionTargets` applies to every pair and case, including the native healthy reading. |
| `TableReplay` | The recorded table one case replays: `table` is the `BoundTable`, `target` walks it in this case, and the capture's injections come from `offers` or else from `capture`, the table walked in its capture case. |
| `TableWalks` | `walks` follows `Request.pairs`: each pair's `TableVisit`s with its ingress row first and every visit before those it sends to, or `None` when the case leaves the pair unsent. `admission` follows `Request.demands.rows`. `live_directions` are the directions some walk sends on. `case` gives the case's rows. |
| `TableVisit` | `action` and `context` (domain row, destination node row) of one row a walk reaches. Each of its `arcs` is (next visit, direction, weight). The next visit indexes the walk, or is -1 where the hop is down or drops. The direction is `2 * i + side` for `RequestNetwork.link_rows[i]`, `side` 1 when sent from end `b`, or -1 for `hand_to`. |
| `RecordedOffers` | A capture's `q`, the `place` of that quantum, and `units`, its injections in units of `q` following `Request.pairs`. |
| `Result` | The request `token`, exact `q`, `studies` and optional engine analysis `native`. When `evidence.units_report` is a `UnitsReport`, it states the same exact `q`. |
| `ResultStudy` | Required `state` is an index into `Request.states`. `name`, `kind` and `status` describe the study and each case; its cases are the request study's. A case that is not `ok` has exactly one `ForwardingFailure` in `case_outputs.failures`, of kind `reaction` or `loss_iteration` (or `search`, a `max_scale` search that could not finish) with a nonempty `message` and an `in_source` of `True` or `False`, and a status of `failed` or that kind; an `ok` case has none. `offered`, `delivered`, `lost_capacity`, `lost_path` and `excused` have case × demand axes in q units. `scale` gives a factor or no factor per `max_scale` case. Supply a list or tuple in case order. The study keeps a tuple; a case that is not `ok` gives no factor. `fullest` gives a `Fullest(edge, load, capacity)` in q units per case when utilization is bounded, whether or not loads are retained. The capacity of a reported direction is positive. If no direction can be ranked, its entry is `None`. `attach` works out the capacities of each case again, and the shares if the study keeps loads, and refuses another direction, load or capacity. `flow` has case × pair axes. `from_a` and `from_b` have case and link axes, with a pair axis before links for capacity. `scope_from_a` and `scope_from_b` place the scope axis after cases and identify it with `load_scopes`. The scope slices sum to the aggregate. A `max_scale` study can give them for the scale that each case found, with zeros for a case without a scale. `declared`, `resolved` and `discarded` use the rate unit. `discard_reason` goes by demand position. `pairs` names endpoints by address. |
| `Leaf` | `demand` indexes `Request.demands.rows`, and `expansion` is the leaf's position within that demand's tree. `source` and `destination` are tuples of model node rows. A pool occupies one leaf, with every member of its group in the tuple. |
| `ResultStudy.leaves`, `leaf_amounts` | For placement, supply the ordered keys in `Request.leaves` and case × leaf counts of `offered`, `delivered`, `excused`, `lost_capacity` and `lost_path`, even when the leaf axis is empty. A capacity or scale search uses empty keys and an empty mapping. |
| `ReplayAmounts` | Demand quantities in q units with their capture `admission`. `ResultStudy.replay` and `tables` are indexed by case. |
| `Request.max_loss`, `max_loss_ratio`, `max_excused` | `DemandBound(key, limit, positions)` in the written order, where `positions` index `Request.demands.rows` and `key` is the place in the list, or `None` for a single number. `None` without the bound. |
| `Request.delay_bounds`, `delay_percentile` | `DemandBound` groups as for `max_loss`. Limits and delays use `RequestNetwork.units.time`. The exact percentile is `None` without groups. |
| `ResultStudy.delay_within` | With a delay bound, supply rows by case and entries by request group even when no histogram is retained. An entry is an integer count in units of q or `DelayRefusal(kind, demand, message)`. Use `ambiguous` when the data fit different counts, or `not-covered` when the method does not settle it. `demand` is a request position in the group. A failed or unjudged case can omit its row by giving `None`. |
| `CaseOutputs.delay_distribution` | Optional case output for placement, with one `DeliveredByPathDelay` per leaf in a measured case. Its `PathDelayBin(delay, delivered_units)` bins have distinct ascending exact delays and strictly positive whole counts. A leaf with no delivery has empty bins. |

For delay, an absent cell has a ready refusal in `RequestNetwork.delay_refusals`, keyed by
`DirectedLink(link=<model link row>, from_=<model node row>)`. `RequestNetwork.require_delay()` returns the
columns only when every forwarding direction has a value. Otherwise it raises `Refused` with all the ready
refusals. The solver neither resolves carrier addresses nor converts time units.

An exclusion's `ActionTargets` holds sorted model node rows, forwarding link rows and sending directions
`(link row, sending node row)`. A direction of a whole excluded link is omitted. Two excluded directions of
one link are represented by its link row alone. An unwritten exclusion is an empty `ActionTargets`.

At attachment, each delay count must be between zero and the group's delivered units, which cannot exceed
its offered units. A histogram must sum to the delivered units of each leaf. Where both are present, the
group's count must match the bins at or below its limit.

Counts use signed int64 or, outside that range, object arrays of exact Python integers. Replay projects the
walk's quantities into `leaf_amounts` in request-tree order, including `admitted`, `unadmitted` and `dropped`.
Read only the quantities applicable to the capture. A failed computation has zero counts in its stored cells
and a diagnostic, not readable zero quantities. Leaf counts must sum to each demand's counts. In a successful
case, `delivered + lost_capacity + lost_path` equals `offered` for a computed placement and `admitted` for a replay,
for each leaf and each demand. `attach` checks the identities, shape and accounting.

`attach` also checks a result against the request's replay plan, case by case. With a plan, each case needs the
`BoundTable` its `TableReplay` names in `tables` and a `ReplayAmounts` in `replay`. Its `admission` is the plan's:
`none` for every demand when the table records offers, which are sent as recorded, and otherwise the walk's
`admission`. Its `demand` gives `offered`, `delivered`, `excused`, `admitted`, `unadmitted` and `dropped`, each a
tuple with one whole, nonnegative integer per demand, not a `bool` or a float; each count equals the sum of the
demand's leaves, and the study's own count where the study also counts it. Each leaf offers what it admits or leaves
unadmitted, and admits what it delivers or drops. When the table records offers, the result's `q` is theirs, nothing
is unadmitted, and in a successful case each leaf offers its recorded units, or excuses them where the case leaves its
pair unsent. Without a plan, `tables` must be empty and `replay` `None`. `attach` checks each case in full before the
next. A result that departs, such as one that routes the cases afresh instead of replaying the tables, is refused
with a `ValueError` that names the question, the study and the first case that departs.

| Optional-output record | Fields and axes |
| --- | --- |
| `CaseOutputs` | `case_count` matches the study. `residual` and `edge_reservations` hold a `DenseOutput`. Ragged outputs, including `plan`, `by_tunnel`, `by_source` and `drops_by_edge`, map case indices to tuples of `OutputRow`; `failures` maps case indices to `ForwardingFailure`. |
| `DenseOutput`, `DenseReading` | `values` is a read-only integer array indexed by stored case, optional output position, direction and forwarding-link position. `unavailable` and `ingress` map cases to diagnostics and ingress readings. A `DenseReading` is one direction × link slice in units of q. |
| `OutputRow` | `position` names a demand or pair position and `expansion` its sub-demand, if present. `value` holds the reading or `OutputUnavailable(reason)`. |
| `MinCut`, `DirectedEdge`, `PoolIngress` | A cut lists its edges in order. A physical edge carries the model link row `link` and sender row `from_`; a pool ingress carries the pool's model-node rows and the model-node row it reaches. |
| `TunnelPlan`, `TunnelFlow`, `TunnelSource` | `plan` gives the mesh plan; `by_tunnel` and `by_source` give tuples of tunnels and source accounts for each row. Traffic amounts are in q units. A `TunnelHead` identifies either a model node row or the node rows of a pool. `drops_by_edge` gives (edge, dropped units) pairs. |

### Campaigns of a time request

A time request with [campaigns](language.md#campaigns) names each element and value once and refers to them by
position:

| Name | Holds |
| --- | --- |
| `time.targets` | a `TimedTarget(kind, name)` for each element that the campaigns or the failures by value can take |
| `time.fields` | a `TimedField` for each field the campaigns set: `values`, all it can have, `initial`, the position of the value of each target at zero, and `forms`, each value as events write it. A `None` in `values` is a field that is not written |
| `time.campaigns` | a `TimedCampaign` for each campaign, by `start`: its `targets`, `set`, pairs of a field and a value, `judges`, the positions in `time.groups` of the groups that judge each target, and `stages` |
| `CampaignStage` | `done`, `hold`, `plans`, the plan for each target of the campaign, `rollback`, a `Rollback(after, plans)` or `None`, and `ordered`, whether work takes the targets in the order of the stage |
| `time.maintenance` | the plans that the campaigns use too, with `campaign` true. Each `TimedTask` of such a plan has its `target` |

`request.run_stages(study, run)` gives the targets of each stage of each campaign in a run, the earlier ones first, and
`request.run_value_faults(study, run)` a `ValueFault` for each failure by value: its `target`, its `carriers`, the
values at which it holds, and its `start`, `after` and `lasts`, drawn already. `fault.at(start, end)` gives the
`TimedFault` for the resolver.

`time.value_sources` says what these failures are drawn from: a `ValueSource` for each policy or set under an item of
`outages`. Its `form`, an `OutageForm`, has `start`, `after` and `lasts` as numbers or laws, and `expand_groups` is
that of the policy. Each `ValueCase` in `cases` is one combination of values, named in `label`, with the `modes` of the
policy and their cumulated weights in `bounds`. A mode has a `ValuePick` for each of its sets: `name`, the `targets`
and `causes` it can take, and either `chances`, one for each, or `count`, how many are picked, with `weights`, the
logarithms of their weights.

A simulator records the [events](#campaigns-in-a-time-answer) and the `tasks`. `attach`
derives `campaigns` and `values` from them if they are left out, and refuses rows that differ.

### Demand timelines

A time solver reads `request.run_amounts(study, run)` for the opening offers, and creates a
`DemandTimeline` with `request.demand_timeline(study, run)` to read later changes.
`timeline.next_change(after)` finds the next boundary strictly after a moment within the run. It returns
`None` if there is no later boundary before the horizon. At that boundary, `timeline.changed_at(at)`
lists the addresses whose scale inputs step and
`timeline.amounts(at)` gives the full exact offer in request demand order. The matrices are before
exclusions and rounding. Each reader keeps its own trajectory state and can read times out of order.
Pass `mean=True` to read the mean series and their boundaries. With changing demand, recorded
`demand_factors` describe the opening draw, and `request.offer_range()` gives the range across opening offers.
For each scheduled boundary within coverage after zero, record one `demand_change` event per address
returned by `changed_at`, with `element: {demand: address}`.

For gate projections, `request.next_gate_change(questions, after)` reads the boundaries of the named
checks, including their own draws if they state `iterations`. It returns `None` at or beyond the horizon.
Use `ask(model, question, base=case, at=moment)` to evaluate a check there. At a closing boundary, pass
`before=True` to read the offers in effect immediately before it. This lets a projection check its final
state at the horizon with a finite series covering the run.


## Time answers

`read_results` and `build_results` read a simulator's `time_runs` list. They do not reconstruct the simulation.
Each entry has a `context` with `model: {digest, document_digest}`, the question address, the study name if named
and the case index. A drawn occurrence adds its zero-based `occurrence`; a run of an exact study has none. An
undrawn control is marked `control: true`. The each-task-alone form adds the task identity to the context. The
list form records task changes as events instead. An entry does not repeat the case's causes, chance or count: the context's
coordinates name one planned run, and the module writes its case from the request (see
[Answers documents](#answers-documents)). An entry with a `case` is refused.

| Table in one context | Additional key | Values |
| --- | --- | --- |
| `run` | — | `status`, asked `horizon`, actually `covered` interval, `time_unit`, `rate_unit`, `precision`, the question's `quiet_time`, the stop reason when relevant, and for a question that uses a mesh `controller: {period, delay, phase, mode}`. `mode` is `worst`, `mean` or `given`, as the question wrote `controller_phase`. Read it there: a phase equal to the period may also be a number given |
| `loss` | `period`, `leaf: {demand, expansion}` | Lost `volume` in rate unit × time unit |
| `downtime` | `period`, `demand` | `duration` for which that demand was short across its leaves |
| `delivery` | `interval`, `leaf` | Optional constant `offered`, `delivered`, `excused` and `loss` by cause, in rate units |
| `peak` | — | Exact `utilization`, first attaining offset `start` and all tied `directions` there, in typed address order. A direction is `{link, from}`, with `to` when needed to identify one wire |
| `convergence` | — | `start` of the final stable interval, if certified, separate from `last_fib_update`. An unestablished reading may carry its `reason` |
| `events` | `instant`, `position`, `element` or task identity | The event `kind`, its cause and the change to the effective case. Waits record what held the task and any violating cases. Tunnels have two kinds, below |
| `health` | `group` | One row per group of the [health policies](language.md#health-policies): the intervals `broken`, when a bound did not hold, and `drained`, as `[start, end, phase]`, when a phase was in force |
| `tasks` | `plan` | One row per plan: the numbers of tasks `done`, `not_started` and `not_finished`, and `end`, when the last task ended, or `null` until all are done. For a plan that a campaign uses they count jobs, see [campaigns](#campaigns-in-a-time-answer) |
| `campaigns` | `campaign` | One row per campaign: its `stages`, when it was `sick` and `displaced`, and how it stood at the end |
| `values` | `field` | One row per field that campaigns set: how many targets held each value over time |
| `tables_at` | `instant` | Optional `table` naming a recorded forwarding snapshot under `results`, or its unavailability `reason` |

`tunnel_down` is recorded when a link that a tunnel uses goes down. Its element is `{tunnel: {mesh, head, tail, links,
weight}}` and its cause the first such link from the head. `tunnels_installed` is recorded when
every router that a controller cycle changes has its groups, or those of a later cycle. Its element is the domain, with the number `cycle` (1 for the first read
after zero), the time `read`, and the tunnels `removed` and `added`. A cycle that changes nothing records no event.

Intervals are pairs `[start, end]` that mean **start inclusive, end exclusive**. Events at a covered instant
are ordered as they happened. Simultaneous unordered changes form one batch with one effective transition.
A table captures forwarding after all events at its instant. Capture offsets come from the runner's
`outputs.tables_at` in model units and are recorded as `run.requested_tables`. An offset outside the horizon
is invalid. An offset inside the horizon but outside actual coverage gets a reason instead of a table.

A solver returns the same rows in `Result.studies` as `TimeStudy(runs, records=captures)` for each request
study. Each `TimeRunResult` carries the model digests, question, named study if any, case index, and the
expected occurrence or control marker. For maintenance taken one task at a time, `context.task` is the task
identity from the request's state. The simulator reports a fixed outage at zero as an event. The module also
includes its picks in the published source case. `attach` checks
these identities, the request's fixed resolution if stated, and the context, run units, horizon and demand
axis. Each peak direction must name exactly one wire in
the request and a sending end on that wire, even when no capture was requested. Record each wire and sending end
only once per peak, regardless of spelling. `Answer.studies` exposes the validated studies.

A study that records loads gives the tuple from `bind_loads` as `TimeStudy.scopes`. Set
`loads=(LoadSeries(roster.scope, directions, loop_intervals),)` on each of its runs. `directions[j]` holds the
`LoadInterval(start, end, value, capacity)` rows of the roster's direction `j`. `TimeRunResult.record()` leaves
the series out, because only the study names its directions. `value` is the traffic rate that passed and `capacity`
the rate in force, both in the run's rate unit.

`attach` and `project_answers` check a series, and refuse the whole answer if one of these does not hold:

- All studies and runs of the question have series, or none has.
- The roster is the one `bind_loads` returns for its links, and every run has its scope and one entry per direction.
- The intervals of each direction cover `run.covered` exactly, in order. A direction that carried nothing has an
  interval with `value` 0. Neighbours with equal amounts are merged. With empty coverage every direction has no interval.
- `value` and `capacity` are multiples of `Result.q`, and `value` lies between 0 and `capacity`.
- `loop_intervals` are `(start, end)` pairs in order, inside the coverage, and neither overlap nor touch.
- Every row is a `LoadInterval`, every sequence a tuple, and every amount and time an `int` or a `Fraction`.

A solver that drops a question's series because they grew too large returns `scopes` and `loads` as `None` in
every study and run, and says why in `Result.load_size_limit`. A `LoadSizeLimit(name, value, unit, context)`
names the limit and the run that exceeded it, by that run's context. If the roster alone exceeds the limit, the
context holds only `model` and `question`. `attach` checks these coordinates and keeps the diagnostic in
`Answer.load_size_limit`. An answers document does not hold it.

Amounts and times are exact integers or `Fraction` values in Python. A document can give a fractional
value as text, for example `'10/11'`. `TimeRunResult.record()` writes fractions in that form. A float
retains its exact binary value. Use `Fraction("0.1234567890123456")` for that exact decimal duration.
A rate of 13 Gb/s lost for that duration gives exactly 1.6049382571604928 Gb.

Write one covered-period row per leaf for loss and per demand for downtime. Write downtime in the request's
demand order. Positive downtime for a demand must have covered-period loss evidence for that demand.
Outside coverage, a capture records the run's stop reason. A captured table has a matching model digest
and `offers.q`. Supply `offers.rows` for every demand expansion and each of its sources, even for zero
offers. Attachment and replay check those keys against the demand leaves. An identity, quantum, coverage or
request token mismatch still refuses the whole answer.

If `attach` cannot walk a validated capture's table, it keeps the time measurements, records the refusal
as the `reason` at that instant, and omits the table from `TimeStudy.records`. For example, it cannot walk
a pooled demand as singleton pairs. Other captures are kept, and reasons supplied by the solver stay unchanged.

A scheduler gate callback returns `GateResult`, a tuple of blocking questions. Return the empty tuple
when every question holds. Ask each gate question with `ask(model, name, base=candidate_case)`. For a
violated answer, use `gate_violations(answer)`. It gives the question's address and measured bound
violations with study, plan state and case coordinates. If the question is refused, use
`gate_refusal_reason(name, error)` for it. Both helpers refuse an answer or request asked without a base, and
evidence of another question. `gate_refusal_reason` takes a `BoundRefused` from attachment, or a refusal that
`ask` on its request raised, which records the question's address however the caller spelled it. A refusal
a solver raised inside `request.answering()`, such as NetGraph's refusal of a recorded table's sharing, reads
the same way.
Any other refusal, such as one from `read_results` while the arguments of `ask` are read, names no question and
is refused.

A gate's `max_delay` violation also keeps `within`, `delivered` and `offered` in whole units. The gate
check verifies their order and the late-or-lost share they imply. The time answer also checks the group
key and the permitted share against the gate question.

A `BoundRefused` from attachment keeps the diagnostic and the state, study and case coordinates of each
failed reading. Its `q` is the gate question's quantum. For example, 20 delivered units at gate `q: "1/2"`
are 10 in the rate unit, regardless of the run's quantum. Any other refusal came before a case was measured,
such as a `forwarding: {table: missing}` that names no recorded table. It has no `q` or `cases`. Its `places`
list where the refusal is in the model, each as a key path with list positions as integers:

```json
{
  "kind": "gate_refused",
  "question": "operating/one-more",
  "message": "Write the address of one forwarding result. 'missing' names no result",
  "places": [["questions", "operating", "questions", "one-more", "forwarding", "table"]]
}
```

A place never holds a file path or a line, and the message names a file's statement by its key path, so two
checkouts of one model write the same evidence bytes. The refusal's own text, for a person, keeps its files. A
refusal that is not about a written statement has no key path and leaves `places` empty, as does a value
supplied by `with_vars`; the message keeps its variable, as in "Read $tab ('cap' from vars)". A place that
starts `[results, <table>]` names the recorded table read, whether the model or `results=` states it. The name
is unique, since a table named in both is refused as `stated-twice` ("'cap' names cap at results/cap, cap at
results/cap"). For example, `[results, cap, model, digest]` places a table computed on another model. A
declaration with `count: 2` states `cap[1]` and `cap[2]` under one key; the place names the one read, as in
`[results, "cap[2]", model, digest]`. Attaching a time answer checks a refusal of this kind for its form and
gate question only: it names no case, so no case is enumerated again.

The scheduler asks a gate for each state its forecast goes through, from now to the end of the work. Add to each entry
`at`, the exact instant of the state that the question refused or found violated. For a blocked wait or a stopped run,
`gate_reason(checks)` then writes `{kind: gate, checks: [...]}`. It refuses an entry without `at`.
Write one entry per blocking question, never a group-level reason or a label such as `case-1` in place
of a coordinate. A stopped run with `status: gate_refused` needs at least one refused question in its
reason. An unavailable capture outside coverage preserves the run's reason.

A physical transition records its `change` or names the position of that change at the same instant under
`batch`. The record with the change can appear before or after a reference to it. Only terminal reports
(`task_never_started`, `task_still_running` or `stop`) may appear at the covered interval's end. In every run with a
baseline a task that is under way there needs its `task_still_running`, also when the run stopped early.
Use `outage_start` and `outage_end` for an outage, at the start and the end of the interval that its cause states.
`attach` refuses one that the question does not have. If the outage is
[announced](language.md#announced-outages), record one `outage_notice` at `known_from` for each of its causes, before the
`outage_start` of the same instant:

```json
{
  "instant": 2,
  "position": 0,
  "kind": "outage_notice",
  "element": {"link": "y"},
  "cause": {"failure": "cut", "effect": "down", "element": {"link": "y"}},
  "start": 5,
  "end": 9
}
```

Leave out `end` if the repair is at the horizon or later. A notice changes nothing in the network, so it has no `change`
and does not interrupt the quiet time. `attach` compares the notices with the question's outages up to the end of coverage.
An outage that starts at the horizon or later has none.

Write a task element as `{task: [upgrade, nodes, B]}`
and a health group as `{group: [plane, domains, planes/one]}`, with the plan or policy as the `cause`:

| Event | When | Fields |
| --- | --- | --- |
| `health_broken` | a group stops meeting its policy | `breaches`, each `{bound, index, value, limit}` as `TimeCaseResolver.broken` gives them |
| `health_restored` | the group meets it again | |
| `health_wait` | the policy is due to drain the group, and a limit holds it | `reason` |
| `health_phase` | a phase of the policy begins | `phase` from 0, and the change |
| `health_end` | the policy releases the group | the change |
| `task_start`, `task_end` | the first phase begins; the work is done | the change |
| `task_phase` | a later phase begins | `phase` from 1, and the change |
| `task_wait` | the task is due, and something holds it | `reason` |
| `task_return` | started work is withdrawn before anything went down, and waits again | `reason` and the change |

A `reason` to wait or return has one of these forms. `at` is the instant in the forecast, never before the event:

| Reason | What holds the task or the policy |
| --- | --- |
| `{kind: windows}` | no window of the plan holds the whole task now |
| `{kind: limits, domain, of, limit, usage}` | `max_unavailable` of `domain` for its `of` (`nodes`, `links` or `domains`), with `usage` already out of service. The only reason of `health_wait` |
| `{kind: health, policy, group, bound, index, value, limit, at}` | a policy of the plan's gate would be broken |
| `{kind: gate, checks}` | questions of the gate, each entry with its `at` |
| `{kind: horizon, at}` | the work would end at `at`, after the horizon |
| `{kind: order, at, members}` | the forecast meets `members`, tasks or groups that compete and that `order` does not rank |

If such members compete in the run itself, nothing says which goes first. The run stops with `status: disputed` and
`reason: {kind: order, instant, members}`, where `instant` is the end of its coverage. It keeps its readings up to there
and its place among the runs.

With [drawn demand](language.md#uncertain-demand) every draw is a run, and a run's `delivery` must offer the amounts of
`Request.run_amounts(study, run)`, rounded up to whole quanta. Add up losses by class with `Answer.lost_by(field)`:

`answer.lost_by("attrs.class")` has a row per study with a map per run, for example `{"gold": 100, "bulk": 0}`, and
`answer.lost_by("priority")` groups the same volumes by priority.

The field is any one value a demand states or inherits. Demands without it are under `None`. A flag and an equal
number, such as `true` and `1`, are one key of a map, so a field that has both is refused. The maps cover the same
period as the rows of `loss`, and a run that measured nothing has `None` instead of a map.

`answer.maintenance_finish()` sums up the `tasks` of all runs but the undrawn control, one record per study: `in_time`
is the share of runs in which every task was over by the question's `finish_by`, and `unfinished` the number of draws,
or in an exact study the chance of the cases, in which a task was not over when coverage ended. A run that stopped
early, for example as disputed, is unfinished if a task was not over by then. Without `finish_by`, `in_time` is `None`. The answers document keeps `finish_by` with the `finish` of each study and derives them again.

`attach` derives `health` and `tasks` from the events before the end of coverage and refuses rows that differ. A task
that ends before then needs its `task_end` at its start plus its `duration`. A task whose time is up exactly at that
end is done, though no event can say so. It is the only started task with neither an end nor a report. A run without a baseline has neither table, and all other runs of a study keep
the same groups and plans. Reading an answers document checks both tables against its events again.

### Campaigns in a time answer

A campaign changes the value of a field on its targets, one stage after another. A value changes when a job ends.
These events have the element `{campaign: sw}`:

| Event | When | Fields |
| --- | --- | --- |
| `campaign_stage` | a stage begins, the first at the start of the campaign | `stage` from 0 |
| `campaign_sick` | the campaign becomes unhealthy, or other targets are unhealthy than before | `ill`, `of`, and `targets`, every unhealthy one |
| `campaign_well` | it is healthy again | |
| `campaign_affected` | a target is unhealthy with the campaign's values for the first time, even if too few are for the campaign to be sick. It stands before the `campaign_sick` of the same instant | `affected`, how many different targets were so far, and `targets`, those that are new. It does not grow while the campaign is displaced or after it is closed |
| `campaign_displaced`, `campaign_restored` | later campaigns take all its targets, or give some back | |
| `campaign_closed` | it was sick for as long as its `rollback` allows, and its targets go back | `stage` |
| `campaign_finished` | its last stage is done, again after `campaign_restored` | `stage` |

A job is a task of a plan that the campaign uses. Its `task_start` and `task_end` carry `set`, the values it installs,
for example `{"attrs.version": {"value": 41}}`. `task_interrupt` says that a failure of the target ended the job without
installing them. The same target can start another job after an end or an interruption. `task_withdrawn` ends a wait
because the target needs no job any more: its campaign was closed or displaced, or it already has the value wanted. It
follows the event that changed this, of a campaign or of another job on the target, at the same instant. It can also
follow the `task_return` of the same task at once, if a gate sent back a job that nothing needs any more. A target that
needs a job again waits anew. A `task_wait` of a job has these further reasons:

| Reason | What holds the job |
| --- | --- |
| `{kind: parallel, plan, limit}` | the plan has `max_parallel` jobs under way |
| `{kind: require, bound, index, value, limit}` | the plan's own `require` would not hold |
| `{kind: busy}` | another job is under way on the target |
| `{kind: campaign, campaign}` | that campaign is sick, so no new job starts for it |

A value of a field has one of three forms: `{value: 41}` for text, a whole number, a flag, a list or a map,
`{number: 41/10}` for the decimal 4.1, and `{absent: true}` for a field that is not written. The items of a list or a
map have forms too: `{tag: 0.5, on: true}` is `{value: {tag: {number: 1/2}, on: {value: true}}}`. The text `"41/10"`,
the flag `true` and the number `1` are thus all different values, also inside others.

A row of `campaigns` holds:

| Key | Value |
| --- | --- |
| `stages` | `{stage, start}` for each stage that began |
| `sick` | intervals `[start, end, ill, of]`: `ill` of the `of` targets were unhealthy |
| `affected` | `[instant, affected]` for each `campaign_affected`. The last one before the closing says how many different targets were hurt before the values went back |
| `displaced` | intervals `[start, end]` |
| `finished` | when it first finished, or `null` |
| `outcome` | how it stood at the end of coverage: `not_started`, `running`, `finished`, `displaced` or `closed` |
| `end` | when that `outcome` began, or `null` for `not_started` and `running` |

A row of `values` has `steps`, each `{start, stop, counts}` with the number of targets at each value, for example
`[{value: 40, count: 30}, {value: 41, count: 2}]`. The order of `counts` has no meaning. `most` is the
largest number of different values at once, and `most_time` for how long there were so many.

A plan that campaigns use counts jobs in `tasks`: `done` have ended, `not_finished` are under way at the end, and
`not_started` are the targets that still wait for one there, each with its `task_never_started`. An interrupted job
and a withdrawn wait count in none of them.

`maintenance_finish` counts a run as in time only if each campaign had also finished by the deadline, or was displaced
at the end. A campaign that was closed did not meet it.

The answers document states each campaign beside `studies`, with its `start`, its numbers of `stages` and
`targets`, its `plans` and the values it gives in `set`, and in `fields` the value of each target at zero. With them the
reader derives `campaigns`, `values` and `tasks` from the events and refuses rows that differ. It also refuses work that
installs a value which no campaign gives and its target did not have at zero. `attach` knows the targets of each
campaign too, so it refuses the value of a campaign that does not have the target.

### Targets and changes in events

A task on one expanded wire can name `{link: fan, ends: [A, B]}` as its target. A task on just
the sending direction uses `{link: fan, from: A, to: B}`.
A hard drain of B writes `change: {drained: {hard: {nodes: [B]}}}`. A soft drain records its
targets under `soft`. The realized metrics and last-resort marks follow from those targets and the
model's drain policy, so the document does not repeat them. An omitted part of a change is unchanged.
An explicit empty part clears that part.
In an effective change's `links` list, identify one wire with `{link: fan, ends: [A, B]}` when the address
makes several wires. Use `{links: fan}` to select the whole record. The exported change identifies concrete
wires and gives the ends wherever the address alone would be ambiguous.
Attachment checks these time records against the same document contract as export. An invalid event or
reason is refused at attachment, with its path in the answer document.

For example, the cut of B–D in a 10 Gb/s diamond can stop 5 Gb/s until a FIB installation at 0.05 s. Over
`[0, 0.1)` the loss is 0.25 Gb and the demand is short for 0.05 s. If the remaining two links each have capacity
11 Gb/s, both sending directions peak at 10/11 at 0.05 s. The same run in ms has horizon 100, downtime 50 and
lost volume 250 Gb/s × ms. Two leaves can each be short for one second with equal individual losses. The
demand's downtime is two seconds if their shortages are disjoint, or one if they coincide.

Read the raw contexts and tables through `Results.time_runs`. In `Results.time_studies`,
`study.value("lost", case)` sums the covered-period leaf volumes, or returns `None` if those totals are
absent. `"downtime"` returns covered-period
durations in demand order, `"peak"` returns the exact maximum and `"convergence"` reads the certified offset
or `None`. Supply `occurrence=1`, for example, if the case number alone is ambiguous. Read a separate undrawn control with `control=True`.

`converged` records a final stable interval of positive duration that meets the question's `quiet_time`;
attaching refuses a run that states another one. A complete window
without such a certificate is `deadline_exceeded` and still has its loss. An earlier stop, such as a
`budget_exceeded`, `gate_refused` or `disputed`, keeps its status and only the covered period. A metric that needs the
complete window cannot use it as if it were complete. An empty covered interval has no peak.
`incomplete_baseline` establishes no interval reading.

## Answers documents

Use `project_answers(model, answers, versions=...)` to export answers attached to that same model object
without `base`. Supply `ngraph`
and `netgraph-core` versions for answers from NetGraph and `netlab-sim` for answers from NetLab-Sim.
The module records its own version. Leave out engines that supplied no answer. NetGraph answers a
recorded-table replay, also where a placement's `forwarding.from` installs a recorded table: the answer
exports replay readings, and its solver and versions identify NetGraph.
The document stores the model view digest
and keeps the answers in the order you supply.

Static results keep the plan states and the cases of each study, with a case's readings next to its
failure consequences. A bounded placement keeps its verdict and every violation in study and case
order. A max-scale case keeps its own search: every case that did not fail gives its `ScaleSearch` in
`evidence`, and `attach` refuses a case without one, naming the case. Every probe is a positive multiple of `resolution`, at most
`up_to`. For a finite maximum, the case's scale is its greatest feasible probe. A probe gives the evidence of its
outcome: totals when it fits or does not, a `RangeRefusal` at the case's quantum when it cannot be offered, a
`ForwardingFailure` when it failed. Its outcome agrees with its totals. Each measured probe reports the requested
units at its own scale, after splitting the rounded demand offers and omitting discarded and excused shares. For
example, rates 4 and 2 at the quantum 1 offer 8 and 4 units at factor 2, so a probe at 2 asks 12 units; totals of
9 units belong to another scale and are refused. Two probes with the same offers have the same outcome, and no
probe fits or fails to fit at or above one whose units cannot be offered. The best placement's totals, when given,
are those of the best probe. The stop reason names what settles the next multiple: `up_to` when
the scale is `up_to`, `resolution` when the next multiple was probed and does not fit, and `offer_range` when the
next multiple was probed and its units cannot be offered. With no feasible probe, the next multiple is the first.
The next multiple not fitting does not show that no larger one fits. The search's `bound` is the solver's claim
that no multiple above it fits, or `None` when `up_to` or a probe that cannot be offered limits the search.
`attach` accepts the scale only if every multiple above it, up to the bound or `up_to`, was probed and does not
fit, has the same offers as such a probe above it, or lies at or above a probe that cannot be offered (offers only
grow with the factor). Placement reads the factor only through the demands' offers, each rounded up to whole
units of `q`, so two multiples with the same offers fit alike. The bound itself is the solver's claim; the module
does not check it. A search with no bound, no `up_to` and no probe that cannot be offered proves nothing. Stop
`unbounded`, with no scale, no best probe, no bound and no `up_to`, states that every multiple fits. A case with
stop reason `unbounded` has no greatest feasible probe and imposes no limit; its probes, if any, all fit and ask
nothing. A case is unbounded only when every positive-rate share is discarded or excused. Otherwise the counted
demand eventually exceeds any finite capacity.
`attach` refuses a search that proves nothing, such as one whose next probe failed. `project_answers` runs the
same check on every study it publishes, and `build_answers` checks what the document's own
fields show: the evidence of each outcome, totals that agree with outcomes and never fall as the scale grows, no
measured probe at or above one that cannot be offered, the best probe, the bound, a stop reason with its probe above
the scale, a stop `up_to` with a scale and no probe above it, one outcome for the measured probes at one scale, and
at least one limited case. Only a `max_scale` case can fail with kind `search`. A static solver supplies its units
report in `Result.evidence` and row delivery,
controller readings or search evidence through the typed result records. Projection refuses missing
required evidence. It does not read the engine's native object. Row residuals and reservations belong to their rows.
A case's residual is what remains after every row, not the sum of those snapshots.

A placement row's `cost_distribution`, when the run asked for it, counts delivered units by the cost of the
path they took: bins of `{cost, physical_path_cost, delivered_units}` in ascending, distinct `cost`. Each bin
delivers at least one unit, and the bins add up to the row's `delivered_units`; a row that delivers nothing has
no bins. `cost` is measured in the reading's `cost_domain`. `physical_path_cost` leaves out a synthetic pool
entrance. A demand split evenly over two paths of cost 2 has one bin. If the cost-2 path carries 5 units and a
cost-4 path carries 11, the bins are 5 at 2 and 11 at 4. A scale search's best rows and probe rows follow the
same rule. A capacity pair's `cost_distribution` is that analysis's own reading and can also be a marginal cost
curve.
Each row's `edge_flows` and `edge_reservations` keeps physical directions in its `links` map and
any synthetic pool entrances in a separate `pool_ingress` list beside it. A physical link named
`pool_ingress` is an ordinary entry in `links`.
Each entrance identifies its source set, sending source and destination tail as `{sources, source, tail}`.
If A sends 2 units into the pool for U and 2 into the pool for V, the row contains two 2-unit readings
with different tails, even though their source set is the same. In Python, supply the tail's model
node row to `PoolIngress(sources, source, tail)`.

A static case and a time run's `case` write a source case the same way. `down` and `drop` list what the
case takes down and what it drops, as `{nodes, links, edges}`, the form of a time change and of `drained`.
`circuits` lists partial circuit losses. `causes` lists each distinct pick once, as `{failure, effect, element}`:

| Field | Value |
| --- | --- |
| `failure` | the address of the failure set that picked the element: a named set, an inline set's path such as `storm/modes/[0]/failures/[0]`, or a group's held set such as `pair/rr` |
| `effect` | `down` or `drop`: the set's own effect, else its mode's, else `down` |
| `element` | `{node}`, `{link}` with `ends` when the address makes several wires, `{link, from}` with `to` when needed, `{physical}` or `{domain}` |

A node, a physical element or a domain names itself, and what it takes with it is in the consequences. Causes
are in order of failure address, then element kind, effect (`down` before `drop`), element and sending node.
A mode that picks one element twice, as in `failures: [cut, cut]`, lists that cause once. A drawn case's
`trace.causes` keeps its first draw's picks, repeats included, in rule and pool order. Each record states what
its failure picked. The consequences are what all the case's causes take together, relative to the healthy
network: a drop adds nothing where another cause of the case already takes the element entirely down, but its
cause is still listed. An `outage_start` or `outage_end` event
names its cause with the same record and the outage's authored interval, `{cause: {failure, effect, element},
interval}`; both parts are required. For example, a failure `cut: {links: B-D}` gives this case:

```json
{
  "down": {"nodes": [], "links": [{"link": "B-D"}], "edges": []},
  "drop": {"nodes": [], "links": [], "edges": []},
  "circuits": [],
  "causes": [{"failure": "cut", "effect": "down", "element": {"link": "B-D"}}]
}
```

A static study combines picks with equal consequences into one case and lists all their causes. Its `cause_weights` array
records the exact weight of each combination. Each entry has sorted zero-based `causes` indices into that case's list and
a reduced `weight` fraction. The weights add up to the case's chance or occurrence count. A combination can have no causes. A case
with zero weight has an empty array. Every static case has the field. A
placement or scale search can also include `selected_loads` with scoped load readings or an `unavailable` reason.

With [drawn demand](language.md#uncertain-demand) each draw is a case of its own with `occurrences: 1`, also when two
draws have the same failures. Its `demand_factors` gives the factor of every record with a drawn scale by address, for example
`{"matrix": "9/10"}`. The result lists those records in `drawn_scales`: the `address`, `distribution` and `sigma`, and the
`demands` it multiplies. The offer of a demand in a draw, before exclusions, is its `declared` amount in `accounting` times its factors.
Case 0 has factors of 1 and is not a draw, so count frequencies over the other cases. There is one case for each of
the `iterations`, in the order of the draws, and its `trace` names the draw. `attach` refuses a result whose offered and excused units of a demand
differ from the demand of that draw. A `max_scale` result
writes `demand: mean` beside `drawn_scales`, and `traffic_matrix: measured` where the model writes `forecast`: its
paths were computed for each demand it tried.

A time study
keeps one run for each set of picks, because different picks can resolve differently over time. A run
publishes the joint consequences of its study picks and the fixed outages active at zero. Static and time cases
match when the same picks are subject to the same group-expansion rules. Its `causes` list those picks; an
outage that starts later is only an event. With `redcut:
{physical: red}` as an outage over the whole run on a link of two red circuits and one blue, a run that picks
`gray: {physical: blue, effect: drop}` lists both causes and drops the link, as the static case of a mode
`[redcut, gray]` does; its control lists `redcut` and two red circuits down. A time run therefore joins the
static case with the same `down`, `drop` and `circuits`. Its causes
are some of that case's causes, and the chances of the runs that join a case add up to the case's chance.
With `first: {links: B-D}` and `second: {links: B-D}` as two modes of weight 1 and 3, the static study has one
case with chance 1 and both causes, and the time study has two runs with chances 1/4 and 3/4 and one cause
each. Cause lists alone do not identify the case. With `p: {links: [B-D, C-D], probability: 0.5}` and
`q: {links: B-D}` as two modes of equal weight, the run whose only cause is `p` on B-D has chance 1/8. It joins
the case with only B-D down, which has chance 5/8 and the causes `p` and `q` on B-D. Its cause is also one of
the causes of the case with both links down.

`project_study(study)` writes one attached static study as the document does, without its readings: `name`,
`kind`, `state` (task identities by address), `drained` (`soft` and `hard`, each `{nodes, links, edges}`) and
`cases`, with `seed` and `iterations` for a drawn study. Every case has `index`, `down`, `drop`, `circuits` and
`causes`. Exact cases have `chance`. Drawn cases have `occurrences` and include `trace` when the case was drawn at
least once. For the failure `cut` above, case 1 is the record shown with `index: 1` and `chance: 1`. A tool that
publishes its own readings of a case writes the case with this call, so its cases match the document's, and it
needs no solver evidence: a run that kept no placement rows has the same cases as one that kept them.
`project_answers` writes each static study from the same record and adds the readings. `project_study` refuses time studies and static studies asked on a base.
`project_answers` accepts time answers and refuses answers asked on a base.

For example, one surviving route of capacity 10 delivers 10 of an offer of 12. A `max_loss: [{demands: gold, limit: 0}]`
bound on that case reads `value: 2, limit: 0`, even when the solver counts eight lost units at
`q: "1/4"`. Fields ending in `_units` count quanta. Scope and capacity-pair `loads` give exact
amounts in the model's rate unit, with `load_basis: traffic`. A case of a scale search that kept its loads has `scopes`
with the `scope` and the `loads` at the scale it found. The amount 2 is a JSON integer and one third is the string
`"1/3"`. A directed wire is `{link, from}`, with `to` where needed to distinguish wires that share
an address. An empty cut is `[]`. An unrequested cut is absent, an inapplicable cut carries its
reason, and a failed case has a diagnostic instead of measured zeros. This distinction also applies
to requested delivery details on diagonal capacity pairs. In a tunnel plan, a headroom penalty that
was not defined is `null`. A measured zero is `0`.

`loss_bounds` lists the loss limits of a placement: `bound` (`max_loss`, `max_loss_ratio` or `max_excused`), `key` (the place in the list,
null for a single number), `limit` and the `demands` it covers. The limits of one list stand in its order. A violation of
a limit from a list repeats its `key`. Reading the document checks that the violations follow from the lost and excused
traffic of the demands.

`max_utilization` is the limit on utilization. With it, each measured case has `fullest`, the direction that the limit
judges, with its `load_units` and the `capacity_units` in force in the case, or null if no direction has capacity.
Reading checks that the violations follow from these directions and, for a recorded table, that none of its
`most_loaded_wires` is fuller. The `configured` there is the capacity before the failures of the case.

Ordinary and recorded-table placement documents keep `time_unit`, `delay_percentile` and `delay_bounds`
when delay is bounded. Each group has a `key` as in `loss_bounds`, a time `limit` and its demand
addresses. Each measured case keeps `delay_within` in the same order, with the key and three counts or
an unjudged case's refusal. If supplied, `delay_distribution` gives the bins on the corresponding leaf
rows or replay pairs. A histogram without a bound still has a `time_unit`. Reading the document checks
the form and arithmetic, including that the delay violations follow the counts. It does not authenticate
the counts against the solver's result.

Time answers keep each run's interval and status, its loss and downtime rows, the directions and
first instant of a witnessed peak, and whether convergence was established. Intervals are pairs
`[start, end]` and exclude the end. A drawn time study states the `seed` and `iterations` it drew
with, and its runs' draw counts sum to `iterations`. An exact study, whose runs carry chances, states
neither. A capture marked `recorded` names a record in that study's
`records`. Each record writes the bound forwarding and capture condition with concrete addresses.
Use both `ends` when a whole-wire target belongs to a record that makes several wires. Give those
records to `build_results({"results": records})` to replay the forwarding.
A capture marked `not_replayable` keeps the reason without a snapshot. A capture outside coverage
is `not_captured` and keeps the reason the run stopped.

A study with load series writes `load_basis: traffic` and one entry in `scopes`, with the `scope` and the `directions`
as `{link, from, to}`. Each of its runs writes one entry in `loads`: the same `scope`, `directions` in the order of the
study's, and `loop_intervals`. A direction is `{"intervals": [[start, end, value, capacity], ...]}`. In this excerpt
the direction from A to C carries 5 and then 10 of a capacity of 11. The direction from C to A is idle.

```json
{"load_basis": "traffic",
 "scopes": [{"scope": {"kind": "domain", "address": "net"},
             "directions": [{"link": "A-C", "from": "A", "to": "C"}, {"link": "A-C", "from": "C", "to": "A"}]}],
 "runs": [{"loads": [{"scope": {"kind": "domain", "address": "net"},
                      "directions": [{"intervals": [[0, 50, 5, 11], [50, 100, 10, 11]]},
                                     {"intervals": [[0, 100, 0, 11]]}],
                      "loop_intervals": [], "loss": null}]}]}
```

The `loss` rows of a load series give the loss by cause and demand priority. For a direction A→B
that carries 100 Gb/s out of 130 over 10 seconds, with all 30 Gb/s of loss in priority 1, the series includes
`{"out": 0, "cause": "capacity", "priority": 1, "intervals": [[0, 10, 30]]}` if A→B is direction 0.
That is 37.5 GB lost. Each `LoadLoss` locates the loss with one of `out` (sending side), `in_` (receiving
side, written as `in` in JSON), or `at` (the router that originated the traffic). Each `LossInterval` holds
`start`, `end` and the loss rate. Rows are ordered by location kind (out, in, at), then by direction index or
router address order, cause and priority.

A recorded `loop` loss falls within a `loop_intervals` mark. A direction carries zero traffic throughout
each interval of `out` loss caused by `down` or `drop`.

An empty `loss` array records zero for the selected directions and all routers over the run's coverage.
Python `None` says that the loss was not recorded, and the document writes it as `"loss": null`. A series without the
field is refused, so a removed reading does not pass for one that was never taken.

A time run that used tunnels writes `run.controller` and the two tunnel events.

Every document has the version `netlab-answers/7`, whatever readings it holds. Reading refuses any other version and names
it: compute the answers again.

The packaged [JSON Schema](../src/netlab_model/ANSWERS.json) defines the document's fields.
`read_answers` and `build_answers` also check relationships such as case indices and capture references. The counts of
a static answer must add up: a request is what was admitted and refused, an offer what was delivered and lost, and
totals, demands and scopes are the sums of their rows, as is the traffic on each direction. Three counts of a row
differ on purpose. `reference_request_units` is what it asked, `offered_units` what the case still offers of that, and
`requested_units` what the row sends once a failure has dropped traffic, so the losses of a case can be less than its
`reference_shortfall_units`. A row whose sources or destinations are all down offers nothing, and the totals leave it
out.

A document alone shows only that its verdicts follow from the limits and capacities that it states. Pass the `model`
that the answers are for to compare these too. The network must have the `view_digest` in the document. The limits of each
answer must be those of its question, with the same demands and percentile and none missing, and so must the limits
that a gate found broken. With `max_utilization`, `fullest` must name a direction that the case leaves open, with its
capacity in whole units, or be `null` when no direction is open. When the document has the loads, it must also be the
fullest one. The model does not show whether the engine placed the traffic correctly.

Both check time answers less closely, since a simulator can write rounded numbers: a volume or a downtime that
disagrees with the recorded delivery is not refused.
Neither needs an engine. They refuse missing or unexpected fields and floating-point values. `read_answers`
refuses a JSON object that repeats a member name at that member, for example `answers /answers/0/q: duplicate JSON member 'q'`.

## Other exported types

The package exports exactly the names this page and [the language reference](language.md) describe. The types
below are the records the calls above take or return.

| Types | What they are |
| --- | --- |
| `Number`, `RecordValue` | an `int`, `float` or `Fraction`; a written value: text, a number, a flag, or maps and lists of them |
| `Column`, `ValueColumn`, `NumericColumn`, `FlagColumn`, `ReferenceColumn`, `NumberPath` | the column kinds `Table.column` returns, by the field's type; `NumberPath` says how a numeric cell is stored: `INT64`, `BINARY64` or `EXACT` |
| `Relation`, `Family`, `Coordinates`, `CoordinateKind`, `LinkTable` | `Table.relation`'s several-elements-a-row form; a table's families and their member coordinates; the links table |
| `CaseRows`, `Picked`, `PlanState`, `RoutingDomain`, `TableKey` | one case's down and dropped rows; one cause of a case, `("down" or "drop", (failure address, element kind, element row))`, as `Cases.causes` lists it; one maintenance state's tasks and drains; a routing domain's row, routers and transit; one recorded-forwarding instruction |
| `DemandTree`, `ReplayPairs`, `DirectionalColumns`, `ScopeKey`, `LoadBasis` | a request's demand tree node; a replay's pairs; numeric columns by sending end (`from_a`, `from_b`); a forwarding scope, `("domain", name)` or `("mesh", name)`; `"traffic"` or `"wire"` |
| `CaseContext`, `Load`, `Delivery` | the model, question, state, study and case a reading belongs to; one scope's load on one sending direction; one leaf's quantities in whole quanta |
| `Units` | `model.units`: `rate`, `resolution`, `precision`, `length` and `time`, each `Stated(value, place)` or `Absent()`. `effective_rate`, `effective_length` and `effective_time` give the unit in force: the stated one, or `Gb/s`, `km` and `s` |
| `ResultEdge`, `EdgeDrops`, `OutputPosition` | a `DirectedEdge` or `PoolIngress`; drops by edge; a (demand or pair position, expansion) key of an optional output |
| `TimeRequest`, `TimedRun`, `TimedFault`, `TimedTask`, `TimedPlan`, `FailureProcess`, `Duration` | a [time request](#asking-a-question) and its runs, faults, tasks, plans, failure processes and their duration laws |
| `MaintenanceFinish` | the share of runs whose maintenance met its deadline, and the runs left unfinished |
| `TimedCampaign`, `CampaignStage`, `Rollback`, `TimedTarget`, `TimedField`, `ValueFault`, `ValueSource`, `ValueCase`, `ValuePick`, `OutageForm` | the [campaigns of a time request](#campaigns-of-a-time-request): their stages and way back, the elements and fields they change, the failures that follow a value and what these are drawn from |
| `Phase`, `Window` | what a task or a policy does from `after` on: `drain` or `down`; when tasks may run |
| `HealthPolicy`, `HealthGroup`, `Breach`, `Limit` | a health policy; one element it selects; one broken bound of a group; one limit of a domain, as a whole number |
| `StaticEvidence`, `UnitsReport`, `InputBound`, `SplitBound`, `RangeConstraint`, `RangeRefusal`, `WeightApproximation`, `QuestionReference`, `RosterReference` | a static solver's question-wide evidence: how it chose `q` and what bounded it |
| `CaseEvidence`, `RowEvidence`, `RowDelivery`, `PlacementTotals`, `DeadCap`, `LinkEvidence`, `DiscardedShare` | a static solver's evidence for one case: rows in leaf or pair order, their delivery, totals, capped forwarding groups, a link by model row, discarded demand shares |
| `ScaleSearch`, `ScaleProbe`, `ProbeRows` | how a solver reached a case's factor on the question's grid: its stop reason, bound, probes and retained probe rows |
| `ControllerTable`, `ProgrammedRouter`, `MemberWeight`, `SourceWeight` | a WCMP controller's programmed weights by destination, router and member, and its source weights |
| `DeliveredByPathCost`, `PathCostBin`, `MarginalCurve`, `MarginalCostBin` | optional distributions of delivered units by path cost and by marginal cost |
| `GateRefusal`, `GateViolations` | the typed evidence of one refused or violated gate question, to which the scheduler adds `at` |

