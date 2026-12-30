# Results and outcomes

This page describes what NetLab-Model gives back to a Python program: a model with its tables, the request
that a question becomes, the answer made from a solver's result, and the JSON document that keeps answers.
[The language reference](language.md) explains how to write the models that the examples read. What only the
author of a solver needs, such as the fields of a request and the rules for a result, stands together at the
end, under [For solver front ends](#for-solver-front-ends).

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
| `model.with_seed(question, seed)` | a new `Model` in which a drawn question has another [seed](#drawing-with-another-seed) |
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
of each section and serializes again only those that changed since the previous call. It still returns the
whole document, the same as outside a session.

A session can also check the library itself, for example in continuous integration. With the environment
variable `NETLAB_CHECK_EVERY_BUILD=1`, each build in a session is assembled a second time from the same inputs,
without running the program's own step again, and the two outcomes are compared: tables, places, written text,
digests and refusals. Each build then takes at least twice the work.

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
| `time_question_refusal(model, question, causes=())` | why no `loss_over_time` question can [follow a case of a placement](#a-time-question-after-a-placement), as a `Refusal` with its places, or `None` if nothing rules it out |
| `value_sources(model, question, reach)` | the [failures that follow a value](language.md#failures-that-follow-a-value) in a time question, as `ValueSource` records |
| `cause_labels(model, causes)` | a pair of failure address and element name for each cause of a case or of a trace, in the order given |
| `installed_equipment(model)` | the platforms and the optics at the ends of wires, default optics included. It needs no prices or power |
| `model_cost(model)` | the [exact cost and power](#quantities-by-question-type) of the model, in total and by hierarchy level |
| `model.warnings` | unpaired link ends, quantity warnings, unread routing facts and links without a route over cut carriers |
| `model.vars` | the top-level named values in force, read-only, with those of the libraries |
| `model.sources`, `results.sources` | a `Source(name, data, library, part, overrides)` for each input, the model document first |
| `model.places` | every `Place` that a declaration was read from. `model.place(id)` gives one of them, and `model.places_at(ids)` several, in the order given |
| `model.named_value_places()` | a pair of places for each written use of a variable: where it is read, and where `vars` declares it. A value that `with_vars` supplied has no such place and is left out |
| `model.link_capacity_place(link, sender)` | the `Place` where the capacity of a link is written for the direction from `sender`. Both arguments are rows |
| `view_digest(model)` | the digest of the network and its domains, `sha256:` and 64 hexadecimal digits |
| `routing_mask(model.domains)` | a boolean for each domain row, true if the domain states forwarding, meshes, drain or transit and so is a routing domain |

A `QuantityWarning` gives the code, source place, record address, amount,
limit and unit. For `traffic-exceeds-links`, the amount is a lower bound on
the traffic that must leave the source. It counts constant offers from a
single source outside its destinations and compares their sum to the rated
sending capacity at that source. It counts the demands selected by each
question together, with the question's fixed scale, and names the question.
A model without questions assumes that all demands are sent together.
`power-max-below-power` compares typical and maximum component power in watts.

An `UnreadField` (code `unread-field`) names a routing fact that has no effect: the `asn` of a node that no domain with
`routing: bgp` holds, or a timer of a domain whose routing does not use it, such as `decision_delay` without BGP. There
is one warning for each `field`, at the place of the first `record`. `others` counts the other nodes or domains, and
`needs` lists what would read the field. A selection that matches on `asn` does not count as a reader. A number that only
selects nodes belongs in `attrs`.

An `UnroutedLinkWarning` (code `unrouted-inter-site-link`) flags links without `via` whose devices are at opposite ends
of a carrier that a failure can cut. It uses the same matching of containing places as `via`. The warning gives the
source `place` and address of the first matching `record`, the `count` of matching links, and up to three `examples`.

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
| `ask(model, name, *, answers=None, results=None, base=None, at=None, before=False)` | the `Request` for a question. `answers` maps the questions that supply a scale to their answers, and `results` holds recorded tables. The last three serve a [question on the state of a run](#maintenance-gates) |
| `attach(model, request, result)` | the `Answer` made from a solver's result, after checking the two against each other |
| `read_results(path, *, max_rows=10_000_000)`, `build_results(document, *, max_rows=10_000_000)` | the `Results` in a file or a map that holds `results`, `time_runs` or both: recorded forwarding for `ask` and time tables to read |
| `forwarding_records(answer, names, *, producer=None)` | the forwarding tables of a replay answer as a document for `build_results`. `names` maps each (study index, case index) to the name of its table |
| `project_answers(model, answers, *, versions=None, worst_loads=False, check=True)` | an [answers document](#answers-documents) with attached answers of one model, ready to write as JSON |
| `unfold_case(answer, study, case)` | a detached placement case with its ordered demand and delivery rows |
| `answer_view(answer)` | one answer of a checked document with the cases of a placement in rows, which are put together from the columns when they are read |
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
| `fraction_text(value, *, ratio=False)` | an exact integer or reduced fraction as text, with no limit on its digit count. Use `ratio=True` to include `/1` on integers |
| `read_fraction(value)` | read integer, decimal or ratio text into a `Fraction`, including literals beyond Python's integer digit limit. Numeric inputs use the conversion of `Fraction`, including the binary value of a `float` |
| `number_display(value)` | a `NumberDisplay` with decimal `.text` to at most 12 significant digits and `.exact` indicating whether it preserves the value |
| `display_number(value)` | the display text with the prefix `about` when rounding changed the value. `str()` on a `NumberDisplay` gives the same text |
| `flow_excused(sources, destinations, down)` | whether a case excuses a flow, which holds if all its sources or all its destinations are down. The arguments are rows or addresses |
| `version_mismatch(package, neighbor)` | a `VersionMismatch(version, needed, installed)` if the installed `neighbor` is outside the bounds that the metadata of the installed `package` writes. It is `None` if the version fits or either package runs from a source tree |

## The outcomes of a call

A call that cannot accept its input raises `Refused`, and one that lacks an input raises `MissingInput`. Both
are subclasses of `ValueError`. A plain `ValueError` means that the program used an object wrongly, for
example with a row number outside a table, a case that a study does not have or a result of another request.

| Exception | Carries | Raised when |
| --- | --- | --- |
| `Refused` | `refusals`, each a `Refusal(rule, message, places, elements, missing_rule, args, with_vars)` | a file, document, address, selection or question fails a check. A file that cannot be read is refused too |
| `BoundRefused`, a `Refused` | also the `studies` that were computed | `attach` cannot give a [verdict or a largest scale](#quantities-by-question-type) because a case has no answer |
| `MissingInput` | `names` | `ask` needs the answer of a question that supplies a `scale`, to be given in `answers`, or `forwarding_records` lacks a name for a table |

The `rule` of a refusal is a short stable word from [the list of refusals](language.md#17-refusals), and its
`message` says what is wrong. `places` tells where, as `Place(source, line, column, key_path)`. A place in a
file prints as `file:line:column`, and one in a map given to `build_model` as its key path, such as
`<records#1>/network/links/l`. `elements` names the model elements involved. With rule `missing-rule`,
`missing_rule` names the rule that the language lacks. For an undeclared field or top-level section, `args`
has its `name` and, if a declared one is close to it, the `suggestion`. If a value given to `with_vars` caused the
refusal, the field `with_vars` has the names of the variables.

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
| `links.end_rows(row, key)` | the node rows of the ends that a written address names on one link, such as a key of its `hardware` |
| `links.reference(row, sender)` | how an answers document names a link, `{"link": "ab"}`, or its direction from a node row, `{"link": "ab", "from": "a"}`. If a record makes several links with one address, a link also has its `ends` and a direction its receiving end in `to` |
| `links.circuit_carriers(row)` | the carriers of a link with a `via` map |

A program that edits the plain data of a link meets its ends as they were written, and one end has several spellings.
`links.end_rows(row, key)` tells which end is meant, so there is no need to compare the texts. It reads a key of
`hardware`, `capacity`, `metric` or `delay` as the model reads it in the record: from the node that holds the link, also
when the link is written inside another link, and from the root only if the address starts with `/`. For a link `f` of
the node `S` with `ends: [r, t]`, the keys `r` and `/S/r` both give the row of `S/r`, and so does the text `r` in `ends`
itself. A rule may also write `S/r`; ask for that as `/S/r`.

The answer is about one link. It is empty if the address is not an end of this link, even if it is one of another link
that the same record makes, and it has two rows if the address names both ends, as `'*'` does here. A variable of
`expand`, such as `$k`, is known only in a key that the record's `hardware` has, in any spelling. In any other address,
and for a name from `vars`, fill in the variable first, or the read is refused.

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
matter of the case, not of the table: see [`case_capacities`](#the-state-of-a-run).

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

`ask(model, name)` turns a question into a `Request`, and `request.solver` names the solver that answers it:
`netgraph` for a static question, including the replay of a recorded table, and `netlab-sim` for a
`loss_over_time` question. Pass a static request to `ngraph.frontend.run(request)` and a time request to
`netlab_sim.frontend.run(request)`, then give the result to `attach(model, request, result)`. The
[examples below](#the-tables-of-an-answer) follow this path.

`run` of NetGraph takes the number of threads in `workers` and the optional readings to keep in `outputs`. Add
`evidence=True` if the answer is to be written with `project_answers`, which refuses a computed answer without
that evidence. From the command line, `ngraph run MODEL.yaml` solves all questions of a model in the right
order and writes `MODEL.answers.json`. If the model also has time questions, name the static ones with
`--question`. `--results -` sends the JSON to standard output, and `--workers 2` limits the threads. Neither
the threads nor the readings to keep are part of the model.

### Questions that need other answers

A placement with `scale: most` takes its scale from the `max_scale` question `most`, so ask and attach `most`
first and pass its answer:

`ask(model, "fit", answers={"most": answer})`

The answer must have been searched on the grid that `most` states now, its `resolution` and `up_to`. One from
another grid is refused at the `scale` of `fit`, and `most` has to be asked again. Without the answer, `ask`
raises `MissingInput`.

`question_order(model, names=())` returns the addresses in an order in which each question comes after those
whose answers it needs, and in address order where that leaves a choice. Without names it covers all questions
of the model, and otherwise the named questions and those that they need. An unknown address or a question
group is refused.

`question_dependencies(model)` maps each question to the questions that its `scale` and `forwarding` name, for
example `"fit": ("most",)`, or to an empty tuple. Not every reference needs an answer. With
`forwarding: {from: healthy}`, a placement repeats the way `healthy` installs its forwarding, on the network
of its own plan state before its failures, and does not read the answer of `healthy`. Only a `max_scale`
question that supplies the scale of `healthy` has to be answered first.

### A time question after a placement

`time_question_refusal(model, question, causes=())` tells whether a `loss_over_time` question can follow a case
of the placement `question`. The `causes` are one simultaneous combination, not all of `Cases.causes`: a case
holds every combination that leaves the same network, and an entry of `Cases.cause_weights` names the members
of one. Here node `B` drops its traffic, or the domain `site` that has only `B` does, and both make one case:

```yaml
# either.yaml
network:
  nodes: {A: {}, B: {}, C: {}}
  links: {ab: {ends: [A, B], capacity: 10}, bc: {ends: [B, C], capacity: 10}}
domains:
  net: {nodes: "**", forwarding: {routing: shortest_paths}}
  site: {nodes: B, failure: {}}
demands: {d: {source: A, destination: C, rate: 1}}
failures:
  site: {domains: site, effect: drop}
  node: {nodes: B, effect: drop}
  either: {modes: [{weight: 3, failures: [site]}, {weight: 1, failures: [node]}]}
questions: {fit: {type: placement, demands: "**", failures: either}}
```

```python
from netlab_model import ask, cause_labels, read_model, time_question_refusal

model = read_model("either.yaml")
cases = ask(model, "fit").studies[0].cases
for causes, weights in zip(cases.causes, cases.cause_weights, strict=True):
    for members, _ in weights:
        if members:
            together = [causes[i] for i in members]
            refusal = time_question_refusal(model, "fit", together)
            print(cause_labels(model, together), "no time question" if refusal else "can be asked")
```

```text
(('node', 'B'),) can be asked
(('site', 'site'),) no time question
```

`refusal.message` gives the reason, here that a time failure cannot drop a whole domain.

The refusal names the placement first in its `elements`. `None` means that nothing in the placement and the
causes rules the question out. It does not promise that `ask` answers: `ask` also refuses a model that lacks a
fact, such as `detection_time`, or states one that the protocol cannot use, such as a delay of zero under
Open/R. A placement with `at` is always refused, because it asks about one moment and a time question about a
whole run, even where the demand is constant and both would lose the same.

### Drawing with another seed

The seed of a drawn question is part of the model. `model.with_seed(name, 4)` returns a model in which the
question draws with seed 4. The value replaces the written one in the question or in the rule that sets it, so
`write_model` writes the new seed, and the answer states it. The `iterations` stay as they are. To repeat a
study with several seeds, make one model for each.

The call refuses a question that writes no seed, a seed that is negative or not a whole number, and a seed
whose replacement would change anything else: one shared by several questions, or one that comes from a named
value or an `expand`. The refusal points to the place where the seed is written.

Changing seeds with `with_seed`, or seeds and grid resolutions with `with_vars`, is usually much faster than a
full build, because the network is taken from the original model. The model is built in full if it uses
libraries, if its questions are held in groups or made by `count`, `expand` or a blueprint, if the changed
value is also read elsewhere, and at the first change after `load_model`.

### The fields of an answer

| `Answer` field | Holds |
| --- | --- |
| `question` | the question's address |
| `studies` | a `Study` for each study of a static question or a `TimeStudy` for each of a time question, in request order. A plan state has one study for each failure record that the question names, or one unnamed study |
| `verdict` | `held` or `violated`, or `None` for a time question or one without limits |
| `violating` | each broken limit as a `Violation`, in the order of plan state, study, case and limit |
| `scalar` | the [largest scale](#maximum-scale) of a `max_scale` question |
| `q` | the quantum in which the solver counted traffic, in the rate unit |
| `rate_unit`, `load_basis` | the unit of all rates, `Gb/s` unless the model states another, and `traffic`: loads are measured as the model's demand rates are, without packet headers |
| `view_digest`, `document_digest` | the digest of the network and its domains, and that of the text from `write_model(model)`. Both are SHA-256 with the prefix `sha256:`. The first reading of `document_digest` writes the model, and is refused if it cannot be written |
| `request`, `evidence` | the request, and what a static solver reports about the whole question, such as how it chose `q` |
| `table`, `producer` | for a replay, the name of the recorded table if the question names one table for all cases, and the program that wrote the tables |
| `load_size_limit` | for a time question, the [limit](#load-series) that its load series exceeded, or `None` |
| `selected_loads` | the [loads of selected cases](#loads-of-selected-cases) of a computed placement, or `None` if the run was not asked for them |
| `native` | data of the solver's own. The studies hold everything that this page describes |

## A study

A static answer has a `Study` for each failure record and plan state. Its cases are numbered from 0. Case 0
has no failures of its own: it is the state in which the study starts, or, in the replay of a single table,
the state with the failures recorded in the capture. Every other case adds the failures of the study to it.
Case numbers can be Python or NumPy integers, but not booleans.

| `Study` member | Gives |
| --- | --- |
| `name`, `kind` | the address of the failure record, or `None` for an unnamed study, and `exact` or `drawn` |
| `state` | the identities of the maintenance tasks in force. A task of a plan whose phases differ ends with `soft`, `hard` or `down`, the effect in force |
| `drained` | the `soft` and `hard` drains of the state, each with node rows, link rows and sending directions |
| `cases` | the failures of all cases, see [below](#the-failures-of-a-case) |
| `chances`, `occurrences` | for each case, its exact chance as a `Fraction` in an exact study, or how often it was drawn in a drawn one. The other is `None` |
| `context(case)` | the `CaseContext` with `view_digest`, question, state, study and case that a reading belongs to |
| `failure(case)` | `None`, or the `ForwardingFailure(kind, message, in_source)` of a case without an answer. `in_source` is true if the forwarding already failed on the network without the failures of the case. It is computed there for `forwarding.from` and for failures that `drop` traffic |
| `value(name, case, *, scope=None, as_float=False)` | a [quantity](#quantities-by-question-type) in the rate unit, with an amount for each demand or pair. With `scope`, the sum over the demands of that scope |
| `value("scale", case)` | the largest scale of a `max_scale` case, a number without a unit, or `None` |
| `search(case)` | the `ScaleSearch` that found the scale, with its `stop_reason`, `bound` and the probes in `history`, or `None` for a case without an answer |
| `offer(case)` | the `ScaleOffer(offered, excused)` of a `max_scale` case: the rates at a scale of 1 that it offers, and that it excuses because all sources or all destinations of the traffic failed |
| `account(name)` | the `declared`, `resolved` or `discarded` rate of each demand, the same in every case |
| `discard_reasons` | why all or part of a demand was discarded: `self_pair`, `filtered`, or `None` if there is no such reason |
| `leaves`, `leaf_value(name, case)` | the leaves of a placement, one for each pair of end groups that a demand is split into, and a quantity for each of them. Leaves that offer nothing are included, discarded shares are not |
| `delivery(case)` | the same quantities as `Delivery` rows with their context, in whole units of `q` |
| `fullest(case)` | for a placement, the direction with the greatest share of its capacity in use, as a `Fullest(edge, load, capacity, ties)`, or `None` if no direction has capacity. `edge` has the link row and the sending node row, and `load` and `capacity` are in units of `q`. Among equal shares the first in address order stands for the case, and `ties` counts the others |
| `delay_within(case)` | the counts that a [delay limit](#limits-and-verdicts) is judged by |
| `pairs` | the (sources, destinations) address pairs of a `max_flow`, or those of a replay in leaf order |
| `scopes`, `scope_of` | the forwarding scopes, `("domain", name)` or `("mesh", "domain/mesh")` in address order, and the position in `scopes` of each demand's forwarding |
| `loads(case, rows, *, pair=None, scope=None)` | for each of the given link rows, a map from the sending node row to the load. A placement gives the total or the load of one `scope`, a `max_flow` that of one pair, by its index in `pairs` |
| `load_rows(case, rows, *, scope=None)` | the loads of a placement as `Load` rows with their context and with addresses for the scope, link and both ends |
| `loaded(case)` | the loaded directions of a replay, the largest load first |
| `table(case)` | the name of the table that a replay used in the case |
| `output(name, case)` | an [optional output](#optional-outputs) |

The demands of a study follow `request.demands.rows`, which orders them by priority and then by address.
`value` returns an `int`, or a `Fraction` where the amount is not whole. Amounts of traffic are always
multiples of `q`, and `as_float=True` converts them. A case that failed has no quantities, so check
`failure(case)` first: reading a quantity of such a case raises `ValueError`.

Loads are kept only if the run was asked for them with `Outputs(loads=True)`. The loads of a `max_scale`
question are those at the scale of the case, and a case without a scale has none.

#### Loads of selected cases

The loads of every case can take much memory in a placement with many failures. NetGraph can keep those of
some cases only, for example of the healthy network and of the failure that loses the most, which it finds
during the run. The caller passes a [load
selection](https://github.com/networmix/NetGraph/blob/v0.30.0/docs/reference/questions.md#retain-loads-of-selected-cases)
to `ngraph.frontend.run`. `answer.selected_loads` then has a map for each study, from the number of a kept case
to an array of units of `q`. Its axes are the scopes in the order of `request.scope_keys`, the links in the
order of `request.network.link_rows`, and the two sending ends, `end_a` before `end_b`. A kept case without
traffic has zeros, and a case that is not in the map was not kept. `Study.loads` reads only what
`Outputs(loads=True)` keeps.

### The failures of a case

`study.cases` is a `Cases` record in which every field has an entry for each case:

| Field | Holds |
| --- | --- |
| `nodes`, `links`, `edges` | what is down. The first two are relations to rows, and `edges` has pairs of a link row and the row of the sending node |
| `drop_nodes`, `drop_links`, `drop_edges` | what drops its traffic, in the same form |
| `circuits` | the partial losses of links, as (link row, carrier row, number of circuits down) |
| `causes` | the picks behind the case, each once, as (effect, (failure address, element kind, element row)). A pick made with `from` has a direction in place of the row. `cause_labels(model, causes)` gives their names |
| `traces` | for a drawn case, its first draw: the number of the draw, the mode and the picks |

If only one direction of a link is cut, the link is in `edges` and not in `links`, and the opposite direction
stays in service:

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

A link record that makes several wires has one address and a row for each wire. Use the row as the key when
you collect loads or failures by link, since the address and the sending node can stand for more than one
wire.

### Optional outputs

`study.output(name, case)` reads what the run was asked to keep with the field of the same name in `Outputs`,
for example `run(request, outputs=Outputs(min_cut=True))`. The command line has a flag for each, such as
`--min-cut`.

| Name | Holds |
| --- | --- |
| `residual`, `edge_reservations` | units left free or reserved on each direction |
| `min_cut`, `saturated_boundary_edges` | the edges of a minimum cut and of a saturated boundary |
| `cost_distribution`, `delay_distribution` | delivered units by path cost and by path delay |
| `plan`, `by_tunnel`, `by_source` | the plan of a mesh, and its traffic by tunnel and by source |
| `drops_by_edge` | units dropped at each edge |

Most outputs are tuples of `OutputRow(position, expansion, value)`, where `position` is that of a demand or a
pair and `expansion` that of a leaf within the demand. `residual` and `edge_reservations` hold a
`DenseReading`, one for the case or one in each row; `reading.link(row)` gives the units of both directions of
a link in the order of its `end_a` and `end_b`. Where a mesh or a maximum flow joins several sources into a
pool, the entrances to the pool are no links of the model: `reading.ingress` lists them, and a cut can name
them as `PoolIngress` beside its `DirectedEdge` records.

`output` returns `None` if the run did not keep the output, and the `ForwardingFailure` if the case failed. A
row to which an output does not apply has `OutputUnavailable(reason)` as its value. `MinCut(())`, by contrast,
is a cut that was found and has no edges.

### The action of one failure cause

`FailureEffects(model)` tells what a single cause of a case takes out of the network, and which other causes
of a study would do the same. Create one instance for a model and reuse it.

For the model above, `cut, = FailureEffects(model).choices("trip", "a-out")` gives one `FailureChoice`. Its
`cause` is the record that an answers document writes, `section` and `row` locate the picked element, and
`action` is a `FailureAction` whose `links` has the one entry `("ab", "a", "b", 1, 0)`: the link loses all
capacity from `a` and none from `b`.

| Method | Gives |
| --- | --- |
| `resolve(cause)` | the `FailureChoice` of a cause from an answers document, as if it were the only one, or `None` if the model has no such element |
| `choices(question, study, *, like=None, include_zero=False)` | each cause that the study can pick, once, whether or not a case of a sample has it. An unknown question or study has none |
| `shared(elements)` | a `SharedFailure`: what fails together with these elements through domains and physical holders |
| `ends(row)`, `capacities(row)` | the node rows and the effective capacities of a link, both in the order `end_a`, `end_b` |

A `FailureAction` has the `effect`, `down` or `drop`, the sorted addresses in `nodes`, and in `links` for each
link its address, its two nodes in text order and the fractions of capacity lost from each of them. If all
parts of a holder suffer the same loss, the holder stands for them. Actions compare and hash by these three
fields, so the actions of two models are equal if both lose a whole site, even if the site has more devices in
one of them. The rows of the model at hand are in `node_rows` and `wire_rows`, the latter as (link row,
fraction lost from `end_a`, fraction lost from `end_b`).

An action with empty fields can mean two things. With `resolved=True` the cause has no effect on the network.
With `resolved=False` the model refuses the cause on its own; dropping one of several circuits, for example,
can be valid only while another failure takes the whole link down.

`like=cause` keeps the choices of the same failure rule with the same effect and an equal action. For a cause
whose action is empty, only the cause itself qualifies. By default `choices` leaves out elements that the
study can never pick. `include_zero=True` adds them: elements of zero weight, and the sets with a probability
or a count of zero. Modes of zero weight stay out.

`shared` takes pairs of a section, one of `nodes`, `links`, `physical` and `domains`, and a row in it. In the
result, `members` has the rows of each section that fail through domains, and `physical` every physical row
that then fails. A holder of carriers fails with the last of them, so `partial` lists each holder that loses
only some, with all of its carriers. For the same reason, pass all failed elements in one call: the results
for each of them do not add up. The effect of several causes at once on nodes and links is in the case itself.

## The tables of an answer

Each reading of a static answer has a key inside its case:

| Reading | Key within the case | Values |
| --- | --- | --- |
| Delivery | demand, expansion, source group, destination group | offered, delivered, excused and lost units, and for a replay those admitted and dropped |
| Loads | scope, link and sending node, and the receiving node if the link record makes several wires | traffic in the rate unit |
| Capacity | source group, destination group | maximum flow |
| Scale | none | the scale factor or `None`, and in `search(case)` why the search stopped |
| Violation | limit and its place in the list | the measured value and the limit |

The `CaseContext` of a `Delivery`, `Load` or `Violation` names the network by `view_digest`, then the question,
plan state, study and case. To store a row apart from its answer, add the answer's `document_digest`, which
also covers the demands and the questions.

Two demands between the same ends keep separate leaves. The amounts of a demand are the sums over its leaves,
and those of a scope the sums over the demands that it carries. The load of a placement on a direction is the
sum over all domains and meshes that send there. The opposite direction is a separate reading.

A count of 840 at `q = 1/4` is 210 in the rate unit. Loads have the same basis as the demand rates. Reading
them with `basis="wire"`, as bytes on the line, is refused with `missing-fact`, because the model does not
state packet sizes and overhead. Utilization is the load of a direction over its capacity, both on this basis.

NetGraph always keeps the delivery of each leaf and, for a placement, the fullest direction of each case. Loads
by scope need `Outputs(loads=True)`, and the flow of each leaf on each link needs `edge_flows=True`. Keeping
more does not change the delivery or the verdict. A load of 0 is a measured zero; readings that were not kept
are refused.

To compare the answers of two models, match elements by address, and the wires of one link record also by
their ends. A recorded forwarding table is valid only for the network and domains it was computed on. After
any change to them, even a new name, the table is refused.

This example replays a recorded table and reads its delivery and loads:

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

### Computed placement

| Quantity | Means |
| --- | --- |
| `offered` | what the demand sends in this case, rounded up to whole units of `q`, without discarded and excused shares |
| `delivered` | what reaches the destinations |
| `lost_capacity` | what found no room |
| `lost_path` | what found no permitted path, or was dropped by a `drop` failure |
| `excused` | what the demand does not send because its own sources or destinations failed |

In every case `offered = delivered + lost_capacity + lost_path`.

`account` gives the rates before rounding, which no case changes. `declared` includes all scales, `resolved`
is the part that has a leaf to carry it, and `discarded` is the rest, for the reason in `discard_reasons`:
`self_pair` for traffic from a node to itself, `filtered` where grouping leaves no pair. The leaves of a
request always take a demand as a whole, so NetGraph and NetLab-Sim either resolve all of it or, if it has no
leaves, discard all of it. An attached answer of another solver can discard a part. A demand with a
`resolved` rate of 3/8 offers one unit at `q = 1`.

A placement with `forwarding.from` keeps the reason why traffic could not be placed when the forwarding was
installed. That share counts once, as `lost_path` if no permitted route existed and as `lost_capacity` if
there was no room, and the failures of a case can add losses to either.

The request already shows how demands are split into leaves:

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

At `q = 1` the demands declare 1 and 9 units. The first goes from a node to itself, so it has no leaf and
sends nothing. The second has one leaf, at position 1, with 9 units. `ngraph run placement.yaml --loads`
computes the placement and its loads.

### Maximum flow

`value("flow", case)` gives an exact amount for each pair in `study.pairs`. Under `mode: combine` a question
has one pair that pools its sources and its destinations, and under `pairwise` one pair for each source and
destination leaf. [Grouping](language.md#11-questions) makes the pairs from groups of nodes instead.

### Maximum scale

NetGraph searches each case separately. `value("scale", case)` is the largest whole multiple of the question's
`resolution`, up to `up_to` if the question writes it, at which the demands fit in the case. It is `None` if
not even the first multiple fits, and also if every multiple fits because the case leaves no demand to carry;
`search(case).stop_reason` is `unbounded` only in the second case.

`answer.scalar` is the smallest scale among the cases that count, which are case 0 of every plan state and the
failure cases with a positive chance or draw count. It is `None` if in one of them nothing fits. Unbounded
cases limit nothing and are left out. If all cases that count are unbounded, there is no largest scale and
`attach` refuses the result; write `up_to` to get one.

A failed router excuses the demands that end there, so a case can have a large scale because it asks for less.
`offer(case)` gives the rates at a scale of 1: the `offered` one, which the scale multiplies, and the `excused`
one. With two demands of 40, one of them to a failed router, both are 40. These are the rates before a probe
multiplies them and rounds each demand up to whole units, so the units that a probe asks for can differ a
little from the product. Every case has its offer, also one in which nothing fits or the solver failed. Compare the
scales of cases together with their `excused`.

### Limits and verdicts

A placement with limits has a `verdict`, judged over the same cases as `scalar`. Meeting a limit exactly
holds.

| Limit | Compared with it |
| --- | --- |
| `max_loss` | `offered - delivered`, summed over all demands or over those that an entry of the list selects |
| `max_loss_ratio` | that sum divided by the `offered` of the same demands. It holds where they offer nothing |
| `max_excused` | the sum of `excused` over the same demands. Excused traffic is not part of `offered`, so the first two limits do not see it |
| `max_utilization` | the load of the fullest direction in the case divided by its capacity |
| `max_delay` | the share of `offered` that arrived late or not at all, against the share that `delay_percentile` permits |

Each break is a `Violation` with the `state`, `study` and `case`, the limit's name in `bound`, its place in
the written list in `key` (`None` for a single number), the `value` and the `limit`. For utilization, `edge`
has the link row and the sending node row. Within a case, violations follow the order of the table and then
that of the written list.

For `max_utilization`, capacity is counted in whole units of `q`, rounded down. Directions without capacity
are left out, and among equally full ones the first in address order is reported. An open direction whose
capacity is below one unit, such as 0.9 at `q = 1`, makes `attach` refuse the whole question, even if only one
case has it. Write a smaller `resolution`, or with `auto` a smaller `precision`.

If a case that counts has no answer, there is no verdict and no largest scale. `attach` then raises
`BoundRefused`, with rule `engine-refused` and the message of each failed case. The answered cases can still
be read from its `studies`. A failure of kind `search` means that the search for a scale could not finish;
`up_to` or a coarser `resolution` can help.

For a [delay limit](language.md#delay-bound), `study.delay_within(case)` has a `DelayWithin` for each entry of
the list, with its `key` and `limit` and the units `within` the limit, `delivered` and `offered`. `share` is
`within / offered`, or `None` if nothing was offered.

`within` is a pair such as `(96, 97)` if the solver knows only that at least 96 and at most 97 units arrive in
time, and `share` is then a pair too. Of 98 offered units, both counts satisfy a percentile of 95 and both break
one of 99, so there is a verdict, and the violation has the pair `value = (1/98, 1/49)`. A percentile of 98 lies
between them. The solver then gives a `DelayRefusal` in place of the count, which names a demand and says why it
could not count it. In a case that counts, a refusal leads to `BoundRefused` too. The method returns `None` if
the case has no delay reading.

In the [New York–Chicago example](../tests/data/delay-bound.yaml), case 5 cuts the shortest route. Its two
remaining paths deliver 40 units each, at 6.8 and 12.5 ms. With a limit of 10 ms, 40 of 80 units arrive in
time. The percentile of 95 permits 1/20 to be late, so the violation has `value = 1/2` and `limit = 1/20`.

### Replay of a recorded table

The replay of a [recorded table](language.md#15-recorded-forwarding-tables) reports `offered`, `delivered`,
`excused` and `dropped`, with `dropped` split into `lost_capacity` and `lost_path`. If the capture was made
with controlled admission, it also has `admitted` and `unadmitted`: admission is decided in the captured
state, so four units admitted there can deliver nothing after a later break. Traffic that the capture did not
admit is `unadmitted` even where the table drops at the source. With admission `none` everything is sent, and
such a drop is `lost_path`. Limits on loss compare `offered` with `delivered` in both.

`loaded(case)` lists the loaded directions as (link row, sending node row, load, capacity). The capacity is
that of the request, before the case takes any circuits away. A table that sends a restricted demand over an
excluded element is refused, not counted as loss.

### Cost

`model_cost(model)` needs no question and returns a `Cost`:

| `Cost` member | Holds |
| --- | --- |
| `capex`, `power`, `power_max` | exact totals |
| `rows` | a `CostRow` for each node path, and one for the root with the path `''` |
| `parts` | the totals split into `CostPart(kind, address, capex, power, power_max)`: `platforms` as one part without an address, `optics` by link and `physical` by element |
| `installed` | the equipment, as `Installed(node, link, component, count, bom_count, by, exclusive)` |
| `physical` | each priced physical element, as `PhysicalPrice(element, component, length, capex)` |
| `apart` | optics at nodes without a platform, as `Apart(link, node, component, count, capex, power, power_max, reason)`. The totals leave them out |

A `CostRow` has its `level` and `path` and the amounts `platform_capex`, `platform_power`,
`platform_power_max`, `optics_capex`, `optics_power` and `optics_power_max`. Money is in the unit in which the
prices are written, and power is in watts. A price per length uses the model's length unit. A missing price,
power or needed length is refused with `missing-fact`. Maintenance does not change the cost, since the
equipment stays installed. The [worked example](language.md#13-equipment-and-cost) shows a complete inventory.

## Time answers

The answer to a `loss_over_time` question has a `TimeStudy` for each failure record, and for each maintenance
task if the question asks about tasks one at a time. Its `runs` are `TimeRunResult` records. A run follows one
set of failures at time zero, or one draw, through the time that the question asks about.

Read the main quantities with `study.value(quantity, case)`:

| Quantity | Gives |
| --- | --- |
| `"lost"` | the volume lost over the time covered, in rate unit × time unit |
| `"downtime"` | for each demand in request order, how long it was short of traffic |
| `"peak"` | the highest utilization of any direction |
| `"stable_from"` | when the final stable interval began, or `None` if none was established |

If a case has several runs, add its number with `occurrence=1`. `control=True` selects the undrawn control,
the run without any drawn failure. `Study` and `TimeStudy` share no other methods.

For example, a 10 Gb/s demand crosses a diamond of links of 11 Gb/s over two equal paths. The link B–D is cut
at time zero, and the routers install the other path after 0.05 s. Over `[0, 0.1)` half of the traffic is lost
for 0.05 s: the lost volume is 0.25 Gb, the downtime 0.05 s, and from 0.05 s on the peak is 10/11. In
milliseconds the same run has a horizon of 100, a downtime of 50 and a lost volume of 250 Gb/s × ms. Downtime
belongs to the demand and not to its leaves: if two leaves of a demand are each short for a second, its
downtime is two seconds if they are short one after the other and one if at the same time.

`answer.lost_by("attrs.class")` adds up the lost volume by class of demand. It gives a row for each study with
a map for each run, for example `{"gold": 100, "bulk": 0}`. The field can be anything that a demand states or
inherits as a single value, such as `priority`. Demands without it are under `None`. A field that is a flag on
one demand and an equal number on another, such as `true` and `1`, is refused, because one map cannot hold
both keys. A run that measured nothing has `None` in place of a map.

`answer.maintenance_finish()` gives for each study a `MaintenanceFinish`. Its `in_time` is the share of runs
in which all work was over by the question's `finish_by`, or `None` without a deadline. `unfinished` is the
number of draws, or in an exact study the chance of the cases, in which some task was not over when the
coverage ended. A campaign must have finished by the deadline too, or be displaced by a later one at the end;
one that was closed did not meet it. The undrawn control is not counted.

### How far a run got

A run covers the time from zero to the end of `run.covered`, which is the horizon unless something stopped it.
Its `status` says how it ended:

| Status | Meaning |
| --- | --- |
| `converged` | the run reached the horizon, and the network was stable for at least the question's `quiet_time` at the end |
| `deadline_exceeded` | the run reached the horizon without such an interval. Its loss is complete |
| `budget_exceeded` | the simulator stopped at its own limit, such as a number of events |
| `gate_refused` | a question of a maintenance gate had no answer |
| `disputed` | tasks or groups competed and their `order` does not say which goes first |
| `incomplete_baseline` | no steady state was found before time zero, so nothing was measured and `value` returns `None` |

A run that stopped early has valid readings for the time it covered. Do not compare them with those of runs
that reached the horizon.

### The tables of a run

Each field of a `TimeRunResult` has the rows of one table. Intervals are pairs `[start, end]` that include the
start and exclude the end.

| Table | Key | Values |
| --- | --- | --- |
| `context` | | the model's digests, question, study, case, `occurrence` or `control`, and `task` when tasks are taken one at a time |
| `run` | | `status`, `horizon`, `covered`, `quiet_time`, `time_unit`, `rate_unit`, `precision`, the `reason` of an early stop, the `requested_tables`, and for a question with meshes `controller: {period, delay, phase, mode}`, where `mode` is `worst`, `mean` or `given` as the question chose the phase |
| `loss` | `period`, `leaf: {demand, expansion}` | the lost `volume` |
| `downtime` | `period`, `demand` | the `duration` for which the demand was short |
| `delivery` | `interval`, `leaf` | rates that were constant in the interval: `offered`, `delivered`, `excused` and the `loss` by [cause](#load-series). Kept on request |
| `peak` | | the highest `utilization`, its `start`, and the `directions` that reached it then |
| `fullest` | `interval` | the `direction` with the greatest share of its capacity in use, its `load` and `capacity`, and `ties`, the number of other directions with the same share. The first in address order stands for them. A row without them is a time in which no direction has any capacity. The rows cover the run without a gap. Kept on request |
| `convergence` | | `stable_from`, the start of the final stable interval, or the `reason` why there is none, and the `last_fib_update` |
| `events` | `instant`, `position`, `element` | what happened, in order, see [below](#events) |
| `recovery` | | the forwarding at time zero, the changes to it and the steps that led to them, see [below](#recovery). Kept on request |
| `health` | `group` | for each group of the [health policies](language.md#health-policies), the intervals in which it was `broken`, and those in which it was `drained`, as `[start, end, phase]` |
| `tasks` | `plan` | the numbers of tasks `done`, `not_started` and `not_finished`, and the `end` of the last one, `None` until all are done |
| `campaigns`, `values` | `campaign`, `field` | see [Campaigns in a time answer](#campaigns-in-a-time-answer) |
| `tables_at` | `instant` | the name of the forwarding `table` captured then, or the `reason` why there is none |
| `loads` | | see [Load series](#load-series) |

A table captured in `tables_at` shows the forwarding after all events at its instant. Its record is in
`study.records` under the same name, and `build_results({"results": records})` makes it available for a
replay.

`read_results` and `build_results` also read a list of such runs under `time_runs`, as a simulator can write
it apart from an answer. `results.time_runs` has the runs and `results.time_studies` groups them into studies
with the same `value` method. In Python, amounts and times are integers or `Fraction` values. In a file, write
a fraction as text such as `'10/11'`: a decimal such as 0.1 is read as the exact value of its binary float.

### Events

Each event has a `kind`, an `element`, and in most cases a `cause`. An event that changed the network states
the difference in `change`, or in `batch` the position of the event at the same instant whose `change`
includes it.

The events `task_start`, `task_phase`, `task_end`, `task_return`, `task_interrupt`, `health_phase` and
`health_end` always state their own `work_effect`, also inside a batch. It is `none` if the transition changed
nothing in the network, `network` if it changed something such as a drain or a capacity, and `carrier` if it
changed whether a link has its carrier. A recovery step that starts with the detection of a carrier change can
name the work that caused it. If two events lead to the same route calculation, the cause of that step can be
`unknown`.

| Event | When | Fields |
| --- | --- | --- |
| `failed`, `repaired` | a failure of the case, of a random process or of a value begins or ends | the change. The `cause` says which of the three it is (below) |
| `outage_start`, `outage_end` | an outage of the question begins or ends | the change. The `cause` holds the `interval` of the outage too |
| `outage_notice` | an [announced outage](language.md#announced-outages) becomes known | its `start`, and its `end` if that is before the horizon |
| `demand_change` | the scale of a demand or a demand set can step | |
| `tunnel_down` | a link that a tunnel uses goes down | the tunnel is the element, `{mesh, head, tail, links, lsps}`, and the first such link from its head the cause. `lsps` holds the numbers of the LSPs on that path. The LSPs of a mesh from a head to a tail are numbered from 0 |
| `tunnels_installed` | all routers that a cycle of the tunnel controller changes have its groups, or those of a later cycle | `cycle`, counted from 1, the time `read`, and the tunnels `removed` and `added`. A cycle that changes nothing has no event |
| `health_broken` | a group stops meeting its policy | `breaches`, each `{bound, index, value, limit}` |
| `health_restored` | the group meets it again | |
| `health_wait` | the policy is due to drain the group, and a limit holds it back | `reason` |
| `health_phase` | a phase of the policy begins | `phase` from 0, and the change |
| `health_end` | the policy releases the group | the change |
| `task_start`, `task_end` | the first phase of a task begins; its work is done | the change |
| `task_phase` | a later phase begins | `phase` from 1, and the change |
| `task_wait` | the task is due, and something holds it back | `reason` |
| `task_return` | started work is withdrawn before anything went down, and waits again | `reason` and the change |
| `task_never_started`, `task_still_running`, `stop` | reports at the end of the coverage | |

The `cause` of `failed` and `repaired` is a record. An element, a failure set and a policy can have the same
name, so `kind` tells where the failure comes from:

| `cause` | Source |
| --- | --- |
| `{kind: case, failure}` | the failure set that picked the element for the case of this run. It fails at 0 and is not repaired |
| `{kind: process}` | the [random process](language.md#faults-and-random-draws) of the element |
| `{kind: value, failure}` | the failure set of an [outage that follows a value](language.md#failures-that-follow-a-value) |

The element of a task is `{task: [upgrade, nodes, B]}`, with the plan, the kind and the target, and that of a
health group `{group: [plane, domains, planes/one]}`. The cause of their events is the plan or the policy.

A `reason` to wait, return or stop has one of these forms. `at` is an instant in the scheduler's forecast,
never before the event itself:

| Reason | What holds the task or the policy back |
| --- | --- |
| `{kind: windows}` | no window of the plan holds the whole task now |
| `{kind: limits, domain, of, limit, usage}` | `max_unavailable` of `domain` for its `nodes`, `links` or `domains`, of which `usage` are already out. This is the only reason of `health_wait` |
| `{kind: health, policy, group, bound, index, value, limit, at}` | a policy of the plan's gate would be broken |
| `{kind: gate, checks}` | questions of the gate: for each the broken limits or the refusal, with its `at` |
| `{kind: horizon, at}` | the work would end at `at`, after the horizon |
| `{kind: order, at, members}` | the forecast meets tasks or groups that compete and that `order` does not rank |

In a `disputed` run the competitors meet in the run itself. The reason of the run is then
`{kind: order, instant, members}`, where `instant` is the end of its coverage.

### Recovery

The `recovery` of a run is a map with three lists. [Steps of the
recovery](https://github.com/networmix/NetLab-Sim/blob/v0.4.0/docs/reference.md#steps-of-the-recovery) in NetLab-Sim says
which steps there are and when each begins and ends.

| List | Fields of an entry |
| --- | --- |
| `initial` | `node` and its `routes` at time zero |
| `changes` | the `instant`, the `node`, and in `routes` only those that changed. Then the `event` that caused the change, or `cause: unknown`, and the `step` that ended with it if one is recorded, or for a change by the tunnel controller only `controller` |
| `steps` | the `kind`, `start` and `end`, the `event` or `cause: unknown`, and the `node`, which the controller's own steps do not have. `after` is the step that ended where this one starts, and `joined` lists others that ended while it lasted and that it also used. A detection has the `link` that it observes. `to` is the receiver of a message, or the far end where the address of a detected link stands for several wires |

`event`, `step`, `after` and `joined` are indices from 0 into `events` and `steps`. For the cut of B–D at zero, in a
network where a router needs 50 ms to write its table, `recovery` contains this change at A and its step. The fragment
leaves out `initial` and the other entries:

```json
{
  "changes": [{"instant": 50, "node": "A", "event": 0, "step": 0,
               "routes": [{"destination": "D", "protocol": "igp", "next_hops": [{"link": "A-C", "weight": 1}]}]}],
  "steps": [{"kind": "fib_update", "node": "A", "start": 0, "end": 50, "event": 0}]
}
```

A route is identified in its entry by the `destination` and, for a route of a mesh, the `mesh`:

| Field of a route | Holds |
| --- | --- |
| `protocol` | `igp`, `open_r`, `bgp`, or `local` for delivery at the node itself. A route that was withdrawn has none |
| `next_hops` | each `link` with its `weight`, and `from` and `to` where several wires share the address. The list is empty for a local route, a withdrawn one and one that uses tunnels |
| `tunnels`, `tunnel_weights` | for a mesh, each tunnel as in the [events](#events), and the weight of each |
| `no_route_weight` | the weight of the traffic that has no tunnel to take |
| `decapsulates` | `true` in the route of a mesh to the node itself if the node can end its tunnels |
| `tunnel_egress` | in the route of a node to itself, outside a mesh, the links onto which it can send a tunnel that passes through |

Weights are relative to each other within a route.

A long path is installed in parts, and routers on the way hold the later ones. In a tunnel, `continuations` says where
they begin: `{after_links: 6, id: 65}` means that the router reached after six links needs part 65 to send the packet
on. The route of a node to itself, outside a mesh, lists the parts that it has in `tunnel_continuations`. A tunnel can
name a part that the router does not have at that time, and its packets are then lost there. An `id` has a meaning only
within its run, and both fields are left out where there is nothing to list.

`controller: {cycle, read, ready, events}` names the cycle, counted from 1, that made a change of mesh routes, the
instant at which it read the network and the instant at which its answer was ready. `events: {first, last}` has the
times of the first and the last change of the network that were new to it, and `{}` says that there was none. If the
answer replaces an earlier one before a router has installed its change, the range can also include the events of the
earlier answer, so `first` can lie before the previous read.

### Campaigns in a time answer

A [campaign](language.md#campaigns) changes a field on its targets, stage by stage, and each value changes
when a job ends. A job is a task of a plan that the campaign uses. Events of the campaign itself have the
element `{campaign: sw}`:

| Event | When | Fields |
| --- | --- | --- |
| `campaign_stage` | a stage begins, the first at the start of the campaign | `stage` from 0 |
| `campaign_affected` | targets are unhealthy with the campaign's values for the first time, even if they are too few for the campaign to be sick | `targets`, the new ones, and `affected`, how many different targets there were so far. Nothing is added while the campaign is displaced or after it is closed |
| `campaign_sick` | the campaign becomes sick, or while it is, other targets are unhealthy than before | `targets`, all unhealthy ones, their number `ill`, and `of` how many |
| `campaign_well` | the campaign is healthy again | |
| `campaign_displaced`, `campaign_restored` | later campaigns take all its targets, or give some back | |
| `campaign_closed` | the campaign was sick for as long as its `rollback` allows, and its targets go back | `stage` |
| `campaign_finished` | its last stage is done, and again after a `campaign_restored` | `stage` |

The `task_start` and `task_end` of a job carry in `set` the values that it installs, for example
`{"attrs.version": {"value": 41}}`. A `task_start` with `set` also carries the
`campaigns` that requested the work, including a campaign whose rollback needs the job.
Only this event carries `campaigns`.
Two more events belong to jobs only. `task_interrupt` says that a failure
of the target ended the job before it installed them; the target can start another job later. `task_withdrawn`
ends a wait because the target no longer needs the job, since its campaign was closed or displaced or it
already has the value. It comes after the event that made the job unnecessary, at the same instant: a change
of a campaign, the end of other work on the target, or the `task_return` of the job itself.

A job can wait for these reasons too:

| Reason | What holds the job back |
| --- | --- |
| `{kind: parallel, plan, limit}` | the plan has `max_parallel` jobs under way |
| `{kind: require, bound, index, value, limit}` | the plan's own `require` would not hold |
| `{kind: busy}` | another job is under way on the target |
| `{kind: campaign, campaign}` | that campaign is sick, so no new job starts for it |

Values are written in a form that keeps their type: `{value: 41}` for text, a whole number, a flag, a list or
a map, `{number: 41/10}` for the decimal 4.1, and `{absent: true}` for a field that is not written. The items
of a list or a map have forms too, so `{tag: 0.5, on: true}` is
`{value: {tag: {number: 1/2}, on: {value: true}}}`.

A row of `campaigns` sums up the events:

| Key | Value |
| --- | --- |
| `stages` | `{stage, start}` for each stage that began |
| `sick` | intervals `[start, end, ill, of]` |
| `affected` | `[instant, affected]` for each `campaign_affected`. The last one before the campaign was closed tells how many targets it hurt |
| `displaced` | intervals `[start, end]` |
| `finished` | when it first finished, or `None` |
| `outcome` | how it stood at the end of the coverage: `not_started`, `running`, `finished`, `displaced` or `closed` |
| `end` | when that `outcome` began, or `None` for `not_started` and `running` |

A row of `values` has `steps`, each `{start, stop, counts}` with the number of targets at each value, for
example `[{value: 40, count: 30}, {value: 41, count: 2}]` in any order. `most` is the largest number of
different values at one time, and `most_time` tells how long there were so many.

For a plan that campaigns use, a row of `tasks` counts jobs: those that ended, those under way at the end, and
the targets that still waited for one there. Interrupted jobs and withdrawn waits are in none of these
numbers.

### Load series

With `netlab_sim.frontend.Outputs(loads=...)` a run keeps the traffic and the capacity of each selected
direction over time. `study.scopes` has one `LoadRoster(scope, directions)`, where `scope` is the routing
domain as `("domain", address)` and each direction a `LoadDirection(link, from_, to)`. In every run,
`run.loads` has one `LoadSeries` for it, whose `directions` follow those of the roster:

| Field of `LoadSeries` | Holds |
| --- | --- |
| `directions` | for each direction, `LoadInterval(start, end, value, capacity)` rows that cover the run without gaps, in the rate unit. An idle direction has intervals with `value` 0 |
| `loop_intervals` | the intervals in which traffic looped |
| `loss` | `LoadLoss` rows, or `None` if the loss was not recorded. An empty tuple says that nothing was lost |

A `LoadLoss` has the `cause`, the `priority` of the demands and `LossInterval(start, end, value)` rows with
the loss rate. It lies at exactly one place: `out`, the position of a direction at its sending side, `in_`,
the same at its receiving side, or `at`, the address of the router where the traffic originated.

| Cause | Where | Meaning |
| --- | --- | --- |
| `capacity` | `out` | the direction was full |
| `down` | `out` | the direction was down. It carried nothing at the time |
| `drop` | any | a `drop` failure took the traffic. A direction with such a loss at `out` carried nothing |
| `hard_drain`, `no_route` | `in_`, `at` | a hard drain, or the lack of a route or of the next part of a tunnel, stopped the traffic at a router |
| `loop` | `in_` | traffic was lost in a loop, within one of the `loop_intervals` |

For example, 130 Gb/s arrive for ten seconds at a direction that can carry 100. The loss of 30 Gb/s, or 37.5
GB in all, is one row with cause `capacity` at `out`.

If the series of a question grow too large, the solver leaves them out of all its studies, and
`answer.load_size_limit` holds a `LoadSizeLimit(name, value, unit, context)` with the limit and the run that
exceeded it. If the list of directions alone is too long, the context names only the model and question. The
other readings of the answer stay complete.

## Answers documents

`project_answers(model, answers, versions=...)` writes attached answers as one JSON document,
`netlab-answers/10`, in the order in which you pass them. The answers must have been asked on the same `model`
object, and not on a base, as those of a gate are. Computed static answers also need the evidence that `run`
keeps with `evidence=True`; a replay does not. `versions` names the versions of exactly the engines that
answered: `ngraph` and `netgraph-core` for static answers, including replays, and `netlab-sim` for time
answers. The version of NetLab-Model is added by the call. With `worst_loads=True`, a `max_scale` answer keeps
the loads of its healthy case and of the cases that limit its scale, and leaves out the others. The readings of
a computed placement are stored in columns, which [Computed placement answers](placement-answers.md) describes.

The call checks the finished document once, against the model and the requests, by the same rules as
`build_answers`. A mistake in an answer, such as units that do not add up or a missing case, is refused
before the document is written.

`read_answers` and `build_answers` read such a document from a file or from a program's own maps, without any
engine. They refuse any other version by its name, and then the answers have to be computed again. The fields
are defined in the packaged [JSON Schema](../src/netlab_model/ANSWERS.json).

A whole number is a JSON integer, and a fraction is text such as `"1/3"`; floating-point values are refused.
Fields that end in `_units` count units of `q`. Loads and limits on loss are in the rate unit, also in a
violation: with `q: "1/4"`, eight lost units against a limit of 0 read `value: 2, limit: 0`. A direction of a
link is `{link, from}`, with `to` where several wires share the address. An empty cut is `[]`. A reading that
was not asked for is absent, or in a computed placement `{"unavailable": "not_recorded"}`. One that does not
apply has its reason, and a failed case has a diagnostic in place of numbers.

### Cases and their causes

A static answer has the plan states and the cases of each study, and each case has its readings beside its
failures. Time runs write their failures in `case` in the same form. `down` and `drop` list what the case
takes down and what drops its traffic, `circuits` the links that lose only some circuits, and `causes` each
pick behind the case once:

| Field of a cause | Value |
| --- | --- |
| `failure` | the address of the failure set that picked the element: a named set, an inline set's path such as `storm/modes/[0]/failures/[0]`, or a set held by a group such as `pair/rr` |
| `effect` | `down` or `drop`: the effect of the set, else that of its mode, else `down` |
| `element` | `{node}`, `{link}` with `ends` if the address makes several wires, `{link, from}` with `to` if needed, `{physical}` or `{domain}` |

For example, a failure `cut: {links: B-D}` gives this case:

```json
{
  "down": {"nodes": [], "links": [{"link": "B-D"}], "edges": []},
  "drop": {"nodes": [], "links": [], "edges": []},
  "circuits": [],
  "causes": [{"failure": "cut", "effect": "down", "element": {"link": "B-D"}}]
}
```

A cause names only the element that was picked. What fails with it is in `down`, `drop` and `circuits`, which
hold the effect of all causes together. A drop of an element that another cause takes down adds nothing there
but is still listed as a cause. Causes are sorted by failure address, element kind, effect, element and
sending node. The `trace.causes` of a drawn case keep the picks of its first draw in the order of the rules,
repeats included.

In a static study, picks with equal consequences form one case. Its `cause_weights` tell how much each
combination of picks contributed: every entry has the `causes`, as positions in the list of the case, and
their `weight`. The weights add up to the chance of the case or to its number of draws. A case of zero weight
has an empty list.

`project_study(study)` writes the cases of one attached static study in this form without the readings:
`name`, `kind`, `state`, `drained` and `cases`, with `seed` and `iterations` if it is drawn. A tool that
publishes readings of its own can use it to number and describe the cases as the answers document does. It
needs no evidence of the solver, and it refuses time studies and studies asked on a base.

### Static and time cases

A time study has a run for each set of picks, because picks with the same static effect can develop
differently in time. To find the static case of a time run, compare `down`, `drop` and `circuits`. If both studies are
exact and have the same failure sets and the same state at the start, the chances of the runs that match a case add up
to its chance. The runs of a drawn study have a number of draws instead of a chance. Compare these numbers only between
studies with the same draws.

Suppose that `first: {links: B-D}` and `second: {links: B-D}` are two modes with weights 1 and 3. The static
study has one case with chance 1 and both causes. The time study has two runs with chances 1/4 and 3/4 and one
cause each.

The causes alone do not identify the case. Take two modes of equal weight,
`p: {links: [B-D, C-D], probability: 0.5}` and `q: {links: B-D}`. The run whose only cause is `p` on B-D has
chance 1/8 and belongs to the case with only B-D down, which has chance 5/8 and the causes `p` and `q`. The
case with both links down also lists `p` on B-D.

The `case` of a time run includes the fixed outages that are active at zero. Later outages are only among its
events, where `outage_start` and `outage_end` give the cause as
`{cause: {failure, effect, element}, interval}`.

### Placements

A row of a placement has three counts that can differ. `reference_request_units` is what the demand asks for,
`offered_units` what is left of it after the case excused traffic, and `requested_units` what the row sends
once a failure has dropped traffic. The losses of a case can therefore be less than its
`reference_shortfall_units`. A row whose sources or destinations are all down offers nothing and is left out
of the totals. See the [placement format](placement-answers.md) for how the
row's offer and the offer inside its delivery result are stored.

Limits are written with the answer, so its verdict can be checked without the model:

- `loss_bounds` has an entry for each limit on loss or excused traffic, with the `bound`, its `key`, the
  `limit` and the `demands` that it covers. A violation repeats the `key`.
- Each measured case of a placement has the `fullest` direction with its `load_units` and the
  `capacity_units` in force in the case, or `null` if no direction has capacity. Among equal shares it is the
  first in address order, and `ties` counts the other directions with the same share. Only an answer of another
  engine without `max_utilization` may leave it out. For a recorded table and `max_utilization` there are also
  the `most_loaded_wires`, whose `configured` is the capacity before the failures of the case.
- `delay_bounds` and `delay_percentile` state the limits on delay in the document's `time_unit`, and
  `delay_within` in each measured case the counts for each of them. `within` is a number, or `[96, 97]` for
  the least and the most units in time if the solver proved only these bounds. The `value` of a violation is
  then such a pair of shares, `["1/98", "1/49"]`.

If the run kept them, `cost_distribution` and `delay_distribution` hold the delivered units by the cost and by
the delay of their path, in ascending order without empty bins. If a path of cost 2 carries 5 units and one of
cost 4 carries 11, the bins of `cost_distribution` are 5 at 2 and 11 at 4. Each has `cost`, measured in the
`cost_domain` of the reading, and `physical_path_cost`, which leaves out the entrance to a pool of sources.
The `cost_distribution` of a maximum flow describes its own analysis and can be a curve of marginal cost
instead.

The `edge_flows` and `edge_reservations` of a row have the links of the model in `links` and the entrances to
a pool of sources in `pool_ingress`, each as `{sources, source, tail}`. The residual capacity of a case is
what remains after all rows, not a sum over them. In the plan of a mesh, `null` stands for a headroom penalty
that was not defined.

With [drawn demand](language.md#uncertain-demand), each draw is a case with `occurrences: 1`, in the order of
the draws, even if its failures repeat. `drawn_scales` lists the records that are drawn, with their
`distribution`, `sigma` and `demands`, and the `demand_factors` of a case give the factor of each, such as
`{"matrix": "9/10"}`. The offer of a demand in the draw is its `declared` rate in `accounting` times its
factors, rounded up, or zero if the demand is discarded. Case 0 has factors of 1 and is not a draw, so leave
it out when you count frequencies.

### Scale searches

Each case of a `max_scale` answer has its search with the probes and the `stop_reason`. A case in which every
multiple fits has the reason `unbounded` and no scale. Every case, also a failed one, has its `offer`: the rates
at a scale of 1 that it offers and excuses, before they are rounded to units. A case that excuses one of two demands
of 40 has `{offered: 40, excused: 40}`. Together they are the resolved rates in `accounting`. The loads of a case,
if kept, are in `scopes` and belong to the scale that was found. With drawn demand the answer states
`demand: mean`, since the search uses the means, and `traffic_matrix: measured` where the model writes
`forecast`, because the paths were computed for each demand that was tried.

### Time runs

A time answer has for each run what the [tables of a run](#the-tables-of-a-run) hold. An exact study gives
each run its chance; a drawn one states its `seed` and `iterations`, and the counts of its runs add up to
`iterations`. If the question has a `finish_by`, the answer states it with the `finish` of each study. With
campaigns, it also describes each campaign beside `studies`, and lists in `fields` the value of each target at
zero.

Every instant asked for in `tables_at` has one of three statuses. `recorded` names a table in the study's
`records`, which `build_results({"results": records})` makes available for a replay. `not_replayable` gives
the reason why the table could not be kept. `not_captured` belongs to an instant that the run did not reach,
with the reason why it stopped.

A study with [load series](#load-series) writes `load_basis: traffic` and one entry in `scopes` with the
directions, and each run an entry in `loads` with the series in the same order. In this excerpt the direction
from A to C carries 5 and then 10 of 11, and the opposite direction is idle:

```json
{"load_basis": "traffic",
 "scopes": [{"scope": {"kind": "domain", "address": "net"},
             "directions": [{"link": "A-C", "from": "A", "to": "C"}, {"link": "A-C", "from": "C", "to": "A"}]}],
 "runs": [{"loads": [{"scope": {"kind": "domain", "address": "net"},
                      "directions": [{"intervals": [[0, 50, 5, 11], [50, 100, 10, 11]]},
                                     {"intervals": [[0, 100, 0, 11]]}],
                      "loop_intervals": [], "loss": null}]}]}
```

`"loss": null` says that the loss was not recorded, and `[]` that nothing was lost. The field is always there,
so that a reading that was removed cannot pass for one that was never taken. A loss row has the place in
`out`, `in` or `at`: if direction 0 loses 30 Gb/s of priority 1 for ten seconds because it is full, the row is
`{"out": 0, "cause": "capacity", "priority": 1, "intervals": [[0, 10, 30]]}`. The document does not say when a
series was left out for its size; only `answer.load_size_limit` does.

A program that runs NetLab-Sim itself can attach the result and write its document in one step, with
`prepare_time_answer(request, result, versions=...)`. That call leaves out the checks of the finished document,
so pass the document unchanged to `check_prepared_time_answer(request, document)` before you use it or the
answer. For the result of any other solver, use `attach` and `project_answers`.

### What reading a document checks

`read_answers` and `build_answers` refuse missing and unknown fields, and `read_answers` also a JSON object
that repeats a member, for example `answers /answers/0/q: duplicate JSON member 'q'`. They then compare the
parts of the document with each other. The counts of static answers must add up from rows to demands, scopes
and totals. Violations must follow from the stated limits and counts, and the readings of a scale search must
agree with its result. The health, task and campaign tables of a time run must follow from its events.

In time answers, recorded delivery must account for the stated volume and downtime in each recorded period.
Without delivery, a check against the request limits each recorded loss to what its leaf offered over that
period.

A document alone cannot show that it answers the questions of the model. Pass `model=` to compare what each
question fixes: the network by its `view_digest`; the studies, cases, causes, chances and draws; the demands
with their rates and factors; the sources and destinations of each row and pair, in their order; the names
of links, nodes and meshes; the units and the scale; the numbers of nodes and directed links and the sum of
capacities in `units_report`; and the limits, with the same demands and percentile and with none missing. In a
time answer this also covers the settings of each run, its outages, tasks and health groups, and the limits that
a gate found broken. A question can take its scale or its forwarding from an answer or a table that is not at
hand. The scale that the document states is then used, and what only the table tells is not compared.

A stated `fullest` must be a direction that is open in the case, with its true capacity and no greater load.
If the document has the loads, it must be the fullest one, with the number of its ties. A stated `residual`
of a case or of a maximum flow must then be the capacity that these loads leave free. That of
a row belongs to its own calculation, and only cannot be above the capacity. In every answer but
a `loss_over_time` one, no load that the document has, also without `fullest`, can be above the capacity
that the case leaves its direction. If it has the flows of only some rows, their sum is the least that the
direction carries: it cannot be above the capacity either, nor fill a direction more than `fullest`. Whether
the engine placed the traffic correctly is not checked in either case, and neither are the counts of a delay
limit.

## Other exported types

The package exports exactly the names that this page and [the language reference](language.md) describe. The
types below are taken or returned by the calls above, or by those
[for solver front ends](#for-solver-front-ends).

| Types | What they are |
| --- | --- |
| `Number`, `RecordValue` | an `int`, `float` or `Fraction`; a written value: text, a number, a flag, or maps and lists of them |
| `Column`, `ValueColumn`, `NumericColumn`, `FlagColumn`, `ReferenceColumn`, `NumberPath` | the kinds of column that `Table.column` returns, by the type of the field. `NumberPath` says how a number is stored: `INT64`, `BINARY64` or `EXACT` |
| `Relation`, `Family`, `Coordinates`, `CoordinateKind`, `LinkTable` | a column with several elements in a row, from `Table.relation`; the families of a table and the coordinates of their members; the table of links |
| `CaseRows`, `Picked`, `PlanState`, `RoutingDomain`, `TableKey` | what is down and dropped in one case; one cause as `Cases.causes` lists it; the tasks and drains of one maintenance state; the row, routers and transit of a routing domain; one instruction of a recorded table |
| `DemandTree`, `ReplayPairs`, `DirectionalColumns`, `ScopeKey`, `LoadBasis` | a node of a request's demand tree; the pairs of a replay; two columns of numbers, one for each sending end of the links (`from_a`, `from_b`); a forwarding scope, `("domain", name)` or `("mesh", name)`; `"traffic"` or `"wire"` |
| `CaseContext`, `Load`, `Delivery` | the case that a reading belongs to; the load of one scope on one direction; the quantities of one leaf in units of `q` |
| `Units` | `model.units`: `rate`, `resolution`, `precision`, `length` and `time`, each `Stated(value, place)` or `Absent()`. `effective_rate`, `effective_length` and `effective_time` give the unit in force: the stated one, or `Gb/s`, `km` and `s` |
| `ResultEdge`, `EdgeDrops`, `OutputPosition` | a `DirectedEdge` or `PoolIngress`; the drops by edge; the (demand or pair, expansion) position of an optional output |
| `TimeRequest`, `TimedRun`, `TimedFault`, `TimedTask`, `TimedPlan`, `FailureProcess`, `Duration` | a [time request](#the-state-of-a-run) with its runs, faults, tasks, plans and failure processes, and the distribution of their durations |
| `MaintenanceFinish` | the share of runs whose maintenance met its deadline, and the runs left unfinished |
| `TimedCampaign`, `CampaignStage`, `Rollback`, `TimedTarget`, `TimedField`, `ValueFault`, `ValueSource`, `ValueCase`, `ValuePick`, `OutageForm` | the [campaigns of a time request](#campaigns-of-a-time-request): their stages and way back, the elements and fields they change, the failures that follow a value and what these are drawn from |
| `Phase`, `Window` | what a task or a policy does from `after` on: `drain` or `down`; when tasks may run |
| `HealthPolicy`, `HealthGroup`, `Breach`, `AvailabilityLimit` | a health policy; one element that it selects; one broken bound of a group; one domain limit with an integer `max_unavailable` and the sources it `counts` |
| `StaticEvidence`, `UnitsReport`, `InputBound`, `SplitBound`, `RangeConstraint`, `RangeRefusal`, `WeightApproximation`, `QuestionReference`, `RosterReference` | what a static solver reports for a whole question: how it chose `q` and what limited the choice |
| `CaseEvidence`, `PlacementRows`, `RowEvidence`, `RowDelivery`, `PlacementTotals`, `DeadCap`, `LinkEvidence`, `DiscardedShare` | what a static solver reports for one case: rows in the order of leaves or pairs, which `PlacementRows` keeps as columns, their delivery and totals, capped forwarding groups, a link by model row, discarded shares of demands |
| `ScaleSearch`, `ScaleProbe`, `ProbeRows` | the search for the scale of a case: its stop reason, bound and probes, and the rows that a probe kept |
| `ControllerTable`, `ProgrammedRouter`, `MemberWeight`, `SourceWeight` | the weights that a WCMP controller programmed, by destination, router and member, and its source weights |
| `DeliveredByPathCost`, `PathCostBin`, `MarginalCurve`, `MarginalCostBin` | delivered units by path cost and by marginal cost |
| `GateRefusal`, `GateViolations` | the evidence of one refused or violated [gate](#maintenance-gates) question |

## For solver front ends

The rest of this page is for authors of solvers and of the front ends that connect them. A front end takes a
`Request`, looks at `request.solver` for the solver that it is meant for, and returns a `Result` with the same
`token`. `attach` checks the result against the request and builds the answer from it.

Do the work inside `with request.answering():`. A `Refused` raised there then records the question and its
base, which a [gate](#maintenance-gates) needs as evidence.

Rows are positions in the model's tables, and positions count within the request or a study, both from zero.
The order of both must survive the translation to the solver and back. Capacities, rates and numeric options
are exact model numbers. A request has no output flags, thread counts or costs: they are arguments of the
front end, and `model_cost(model)` gives the costs. `resolved_network(model)` returns the same
`RequestNetwork` for a model without questions. `divided_systems(model)` returns the AS numbers that several
parts of the network have, as `BgpPlan.part` tells them apart, also without a question.

### The request

| `Request` field | Holds |
| --- | --- |
| `token`, `model`, `question`, `type`, `solver` | the identity of the work |
| `network`, `demands`, `flows` | the network, the demands, and the ends of a `max_flow` |
| `demand_names` | a tuple of model demand addresses in the order of `demands.rows` |
| `studies`, `states` | the studies with their cases, and the plan states that they refer to |
| `forwarding_models`, `scope_keys` | the forwarding of each domain and mesh that carries demands, and the name of each as a scope, in the same order. `Study.scopes` sorts them differently: domains before meshes, each by address |
| `forwarding` | where the forwarding comes from: `None` if each case computes it, a `ForwardingModel` for the optimizing controller of a capacity question, an `InstalledBefore` for `forwarding.from`, or a recorded table |
| `leaves`, `demand_trees`, `pairs` | how the demands are split |
| `scale`, `scale_from` | the exact factor on all demands, and the questions whose answers gave it |
| `scale_resolution`, `scale_up_to` | the grid of a `max_scale` question: its step, and its end or `None` |
| `max_loss`, `max_loss_ratio`, `max_excused`, `delay_bounds` | the limits as `DemandBound(key, limit, positions)` in written order, where `positions` index the demands and `key` is the place in the list, `None` for a single number. A limit that is not written is `None`, and `delay_bounds` is empty |
| `max_utilization`, `delay_percentile` | the limit as a ratio, and the exact percentile of the delay limits |
| `replays` | for a question on recorded tables, a `TableReplay` for each case of each study; empty for any other |
| `time`, `controller` | what only a time question has: the [`TimeRequest`](#the-state-of-a-run), and the `TunnelController` if a mesh is used |
| `bgp` | the `BgpPlan` of a question that computes BGP, also if meshes take all its demands |
| `base`, `at`, `before` | the state and moment on which a [gate question](#maintenance-gates) is asked |

`request.for_case(study, case)` returns a placement or scale request with only this static case and case 0, to
measure a case again. It keeps the `offer_range()` of the whole question, the smallest and largest offer of
each demand over all its cases or runs, so a solver that chooses its quantum from that range counts the case
in the same units.

#### The network

`RequestNetwork` has the links that carry traffic in `link_rows`, and the node rows of their ends in `a` and
`b`. `capacity`, `metric` and `delay` each have the columns `from_a` and `from_b`, in the same order, for the
two sending ends. Capacity is in the rate unit and delay is the one-way propagation time in `units.time`.
`leaves` has the rows of the nodes without children, and `routing_domains` the routers of each domain and
which of them carry transit. `units` is a `RequestUnits` with the unit of rates and that of times, `s` or
`ms`, and with the `resolution`, which is `q` or `"auto"`, and the `precision` with which to choose `q` in the
second case, 1/1000 by default.

A direction without a known delay has a ready refusal in `delay_refusals`, under `DirectedLink(link, from_)`.
`require_delay()` returns the delays if all directions have one, and otherwise raises `Refused` with all these
refusals. `node_local_repair` and `node_switchover` have the written flags by node row, and `None` where
nothing is written. A solver whose answer depends on an unwritten flag refuses with `missing-fact` and names
the node and the field.

#### The plan states

A `PlanState` has the identities of the tasks and what they do. `exclude`, `last_resort` and `soft` list
nodes, links and directions. `last_resort.nodes` marks only the addresses of the nodes, whose outgoing
directions are in `last_resort.links` and `last_resort.edges`. `down` has the causes of the tasks that took
their elements down. `metric` has (link row, sending node row, metric in force), and `prefix_metric` (node
row, metric added to its addresses). Under `bgp`, `as_path_prepend` has (node row, N) for a drained node and
`link_as_path_prepend` (link row, node row, N) for an end that repeats its AS number N more times on this
link. A link inside an AS is in `metric` instead.

#### The demands

`RequestDemands` has the demands in `rows`, by priority and then by address, and every other field follows
this order. `source` and `destination` relate each demand to node rows, with labels in the order of these
rows, `forwarding` gives the position of its forwarding model, and `exclude` what it must not use. `scale` is
the product of the scales written on the demand and its sets, with the mean of a drawn one. An
`ActionTargets`, as in `exclude`, has sorted node rows, link rows and directions (link row, sending node row).
A link of which both directions are excluded is listed only as a link, and nothing excluded gives an empty
record.

A demand is split by its tree in `demand_trees`. A `DemandSplit` divides whole units over its ordered
children, a `DemandFlow` names the rows of its ends and its branch, and a `DemandUnplaced` stands for a demand
that is discarded whole, with the reason. `leaves` lists the flows of all trees as
`Leaf(demand, expansion, source, destination)`: the position of the demand, the position of the leaf within
it, and the node rows of both ends. A pool of nodes is one leaf with all its members.

With [drawn demand](language.md#uncertain-demand), `drawn_scales` lists the drawn records and `drawn_by` the
positions of those that multiply each demand. `drawn_range` gives the smallest and largest factor of each
demand. Each draw of a static study is a case, whose factors are in `RequestStudy.demand_factors`, and
`request.case_amounts(study, case)` gives its offers before exclusions and rounding. `attach` refuses a result
in which the offered and excused units of a demand do not add up to its offer, rounded up. For a demand
without leaves, such as one from a node to itself, they must be zero, although `case_amounts` still gives its
rate. In a time question each draw is a run, and `request.run_amounts(study, run)` gives its offers at the
start.

#### The flows

The `FlowRequest` of a `max_flow` has the rows of `source` and `destination` and the `mode`, `combine` or
`pairwise`. With grouping, `pairs` lists the pairs of source and destination rows, and otherwise it is `None`.
Its `exclude` applies to every pair and case.

#### The forwarding

A `ForwardingModel` has the row of its `domain`, the name of its `mesh` or `None`, the `routing`, the
`admission` and, for a mesh, `count` and `up_to`. `options` has each field that the routing reads, with the
default of one that is not written; a field without a default is there only if it is written. `routes`,
`supports`, `weights` and `forwarding_groups` use the names of this domain, and `wcmp_controller` gives the
scope and the two device sets of such a controller. `place(path)` gives the place of a written field, for a
refusal.

For `open_r` in a static question, the metrics of the network and the states are already the larger of the two
directions. A link with a capacity of zero on one side is in the `exclude` of every state, with its written
capacities unchanged, and a `down` of one direction puts both into `cases.edges` when routes are computed
again, while its cause keeps the direction that was picked. A time question instead has the metric of each
direction, and `request.time.open_r_timers(model, domain)` gives the written timers. Under `bgp`,
`options["igp"]` names the IGP inside each AS, `open_r` or `shortest_paths`, if there is one.

| Record | Holds |
| --- | --- |
| `BgpPlan` | what runs under `bgp` with nothing failed: the `domain`, the `asn` of each node row, the `part`, which names the part of its AS that each node row is in by the first row there, where the nodes of a part have an IGP path to each other, the nodes with `ebgp_export: own` as `own_only`, the `allowas_in` of each node row, the `sessions`, the `igp_links` inside an AS, the `drain_asn`, a private AS number that no node has, for the paths that a drained router sends inside its AS, the `forwarding` of the domain, and `decision_delay` and `spf_delay`. Both times are `None` in a static question, and `spf_delay` also without an IGP |
| `BgpSessions` | arrays with a position for each session, eBGP first: the `link` row, and the node rows `a` and `b`. An iBGP session runs between two loopbacks and has the link -1, with `a` < `b` |
| `TunnelController` | the `domain`, its own `forwarding`, which `bgp` also uses, and the times `period` between two reads, `delay` from a read to the new tunnels, and `phase` from zero to the first read. `mode` says how the question chose the phase: `worst`, a whole period and the default, `mean`, half a period, or `given`, a number. A run writes `record()` as `run.controller` |
| `TopologyEdge`, `TunnelOffer`, `Tunnel` | what a simulator and a placer of tunnels exchange at each read: a direction that the controller knows, with `link`, `from_`, `metric` and `capacity`, and in `loads` the traffic beside the meshes that it carries, as pairs of a priority and a rate; the `rate` that a `head` sends into a `mesh` toward a `tail`, where zero still asks for tunnels; and a path for these three, with its `links` in order from the head and in `lsps` the numbers of the LSPs that take it. `lsp_units(first, units, lsps)` says how many units each LSP takes ([sharing](language.md#how-demands-share-the-lsps)) |

#### Recorded tables

A `TableReplay` has the `table` of its case and in `target` the walks through it. The traffic that enters
comes from `offers`, a `RecordedOffers` with the `q` and the units of the capture, or, if the table records
none, from `capture`, the walks in the state in which the table was captured. In a `TableWalks`, `walks` has
for each of `request.pairs` its `TableVisit` records, the first at the ingress and each before those that it
sends to, or `None` if the case leaves the pair unsent. A `TableVisit` has the `action`, the `context` as
(domain row, destination node row) and `arcs` of (next visit, direction, weight). The next visit is -1 where
the hop is down or drops, and a direction is `2 * i + side` for `link_rows[i]`, with `side` 1 if it is sent
from `b`, or -1 for `hand_to`.

### The result

A `Result` has the `token` of the request, the exact `q` in the rate unit, a study for each study of the
request, and optionally `native`, data of the solver's own. `evidence` reports on the whole question; if it
has a `UnitsReport`, that states the same `q`. A solver that keeps the [loads of selected
cases](#loads-of-selected-cases) of a computed placement gives them in `selected_loads`, a map for each study.
Only cases with status `ok` can have loads, and where the study also has loads by scope, the two must agree. A
time solver returns [`TimeStudy`](#what-a-time-result-must-hold) records, and all others `ResultStudy`:

| `ResultStudy` field | Holds |
| --- | --- |
| `name`, `kind`, `state` | as in the request, with `state` as a position in `request.states` |
| `status` | `ok` for each case, or `failed`, `reaction`, `loss_iteration` or `search`. A case that is not `ok` has one `ForwardingFailure` in `case_outputs.failures` with a message, and no case that is `ok` has one |
| `offered`, `delivered`, `lost_capacity`, `lost_path`, `excused` | units of `q`, by case and demand |
| `leaves`, `leaf_amounts` | for a placement, `request.leaves` and the same five quantities by case and leaf, also if there are no leaves. Both are empty for a capacity or scale search |
| `declared`, `resolved`, `discarded`, `discard_reason` | rates before rounding, and the reason, by demand |
| `scale` | for `max_scale`, a factor or `None` for each case, as a list or tuple |
| `fullest` | for a placement, a `Fullest(edge, load, capacity, ties)` in units of `q` for each case, or `None` if no direction has capacity. `max_utilization` needs it even if loads are not kept |
| `delay_within` | with a delay limit, a row for each case with an entry for each limit: the count of units in time, a pair `(least, most)` of proven bounds on it, or a `DelayRefusal(kind, demand, message)`. Its kind is `ambiguous` if the data fit several counts on both sides of the limit and `not-covered` if the method cannot decide. `attach` refuses a pair on both sides of the limit in a judged case. A case that failed or is not judged can have `None` |
| `pairs`, `flow` | the pairs of ends by address, and the flow by case and pair |
| `from_a`, `from_b` | the loads by case and link; for capacity by case, pair and link |
| `scope_from_a`, `scope_from_b`, `load_scopes` | the loads by case, scope and link, and the scopes. They add up to the loads above. For `max_scale` they belong to the scale of the case and are zero without one |
| `replay`, `tables` | for a replay, the `ReplayAmounts` and the `BoundTable` of each case |
| `case_outputs`, `evidence` | the optional outputs, and what the solver reports for each case |

Counts are signed 64-bit integers, or Python integers in an object array if they do not fit. A failed case has
zeros in its cells, which are never read as quantities. In every other case the leaves of a demand add up to
its counts, and `delivered + lost_capacity + lost_path` is what was `offered`, or in a replay what was
`admitted`.

`attach` works out the capacities of each case again. It refuses a `fullest` that names another direction,
load, capacity or number of ties than it finds, and a load above the capacity; the shares of all directions can
be compared only if the study keeps its loads. A count for a delay limit lies between zero and the delivered
units of the demands, and these do not exceed the offered ones. If the case also has a delay distribution, the
count must equal the sum of its bins up to the limit.

A replay has further quantities in `leaf_amounts`: `dropped`, and if the capture records controlled admission
`admitted` and `unadmitted`. For each case, `tables` has the table that the plan names, and `replay` the
counts of each demand as whole numbers with the `admission` of the plan, which is `none` if the table records
offers. Then `q` is that of the table, nothing is unadmitted, and each leaf offers its recorded units or
excuses them. A result that computed new routes in place of the replay is refused with a `ValueError` that
names the first case that differs. For any other question, `tables` is empty and `replay` is `None`.

### Optional outputs of a result

| Record | Holds |
| --- | --- |
| `CaseOutputs` | the `case_count`, the outputs by name and the `failures` by case. `residual` and `edge_reservations` are `DenseOutput` arrays; the others, such as `plan` and `drops_by_edge`, map a case to `OutputRow` records |
| `DenseOutput`, `DenseReading` | `values` is a read-only integer array by stored case, position if there is one, direction and link. `unavailable` and `ingress` map cases to reasons and to readings of pool entrances. A `DenseReading` is one slice of direction × link |
| `OutputRow` | the `position` of a demand or pair, the `expansion` of a leaf, if any, and the `value` or an `OutputUnavailable(reason)` |
| `MinCut`, `DirectedEdge`, `PoolIngress` | a cut lists its edges in order. A `DirectedEdge` has the `link` row and the sending row `from_`, and a `PoolIngress(sources, source, tail)` the rows of the pool, of the source and of the node that it reaches |
| `TunnelPlan`, `PairPlan` | the plan of the LSPs that a demand uses. Its `pairs` have a `PairPlan` for each `head` and `tail`: the `design_demand` that the LSPs were laid for, their `tunnel_count` and how many are up, `tunnels_up`, and the `bandwidth` that they are planned with together or, in a `distributed_te` mesh, reserve. It is below `design_demand` if some [share fits on no path](language.md#how-a-controller-lays-lsps). In units of `q` |
| `TunnelFlow`, `TunnelSource`, `TunnelHead` | one tunnel, the account of one source, and a head that is a node or a pool of nodes. Traffic is in units of `q` |
| `DeliveredByPathDelay`, `PathDelayBin` | `delay_distribution` has one record for each leaf of a measured case. Its bins `(delay, delivered_units)` have ascending exact delays and positive counts that add up to the delivered units |

### The search for a maximum scale

Each case of a `max_scale` result that did not fail gives its `ScaleSearch` in `evidence`. `attach` uses it to
check that no larger multiple of the resolution could have been the answer, so it refuses a case without one.

A probe is a positive multiple of `resolution`, at most `up_to`, with the evidence of its outcome: totals if
the demands fit or do not fit, a `RangeRefusal` if the units cannot be offered, or a `ForwardingFailure`. The
totals state the units requested at that factor, after each offer is split and rounded up and without
discarded and excused shares. For example, rates of 4 and 2 at `q = 1` request 12 units at factor 2, and
totals of 9 at this factor are refused. A placement depends on the factor only through these units, so two
probes with the same offers must have the same outcome. No probe has totals at or above a factor whose units
cannot be offered, since offers never fall as the factor grows.

The scale of the case is its greatest feasible probe, and the best placement, if the evidence has one, has the
totals of this probe. The stop reason says what settles the next multiple, which is the first one if nothing
fits:

| Stop reason | Means |
| --- | --- |
| `up_to` | the scale is `up_to` |
| `resolution` | the next multiple was probed and does not fit |
| `offer_range` | the next multiple was probed and its units cannot be offered |
| `unbounded` | every multiple fits, because all demand with a positive rate is discarded or excused. The search has no scale, best probe, bound or `up_to` |

A larger multiple can fit although the next one does not. The `bound` of the search is therefore the solver's
claim that nothing above it fits, or `None` if `up_to` or a probe that cannot be offered already limits the
search. Every multiple between the scale and that limit must have been probed without fitting, or have the
same offers as such a probe above it, or lie at or above a probe that cannot be offered. A search without any
limit proves nothing and is refused, as is one whose next probe failed. The bound itself is taken on trust.

`project_answers` relies on that check. It checks the finished document, like one that is read back, as far
as its own fields allow. If you still work on the document before you write it, pass `check=False` and give
the final form to `build_answers` with the model: a mistake made in between is then refused too.

Only a `max_scale` case can fail with the kind `search`, which says that the search could not finish.

### The state of a run

`request.time` is a `TimeRequest` with the `horizon`, `unit` and `quiet_time`, the `outages`, the failure
`processes`, the plans in `maintenance`, and the [health policies](language.md#health-policies) in `health`.
`groups` has the groups of all policies and `limits` the [limits](language.md#limits-on-unavailable-elements)
of all domains; policies refer to both by position. `detection_time`, `fib_update_time` and `spf_delay` read a
timer of the model. Each request study lists its runs in `time_runs` as `TimedRun` records with the failures
at zero in `initial` and with a chance or number of draws. `run.process_faults(model, time)` yields the faults
of the random processes.

The module does not decide when a task starts, how routing reacts or how much traffic is lost. For each
instant of a run, a `TimeCaseResolver(model)` works out what the active faults, the tasks under way and the
drained groups do to the network. Keep one resolver for a model. `tasks` pairs each task with the position of
its current phase, and `drains` each drained group with that of its own:

| Call | Returns |
| --- | --- |
| `resolve(active, tasks=, drains=, capacities=)` | the `EffectiveTimeCase`: what is down and dropped, including tasks in a `down` phase, what is drained, and in `capacities` the links that no longer have the capacity of the model. Pass `capacities` as pairs of a link row and its capacity now |
| `on_base(base, faults)` | what is down and dropped if more faults are added to such a case |
| `broken(active, tasks)` | for each of `time.groups`, the bounds that do not hold, as `Breach(bound, index, value, limit)`. `index` is the item in the bound's list |
| `usage(active, tasks, drains)` | for each of `time.limits`, how many elements count toward it |
| `touched(task, active, tasks)` | the positions of the groups with a member that this task takes and that no active fault or other task has taken |
| `failed(task, active)` | whether faults already take down or drop everything that the task works on. Its gate is not asked then |
| `unmet(task, active, tasks, replacing=)` | the bounds of the plan's own `require` that would not hold if the task started now. `min_up` leaves out the faults in `replacing`, those of a value that waiting work replaces |

For `usage` and `touched`, a task or a drained group takes everything that would be down if its element were,
whatever its phase.

`TimedFault.known_from` is the instant from which a forecast may use the `start` and `end` of a fault. If it
is `None`, the fault was not announced, and its end is unknown until it comes. An `end` at the horizon
promises no repair.

`case_capacities(model, network, circuits, capacities=())` gives the capacity of the links that lost some
circuits or that work gave [another capacity](language.md#capacity-in-a-campaign), as a pair for the ends `a`
and `b` under each link row. Pass `case.failures.circuits` and `case.capacities`. All other links have the
capacity of the network. `open_capacities(model, network, case, q, *, drained=None, capacities=())` gives what
each link leaves to traffic, as a pair for each of `link_rows` in whole units of `q`. A direction that is
down, hard drained or drops its traffic has zero, and an open one with less than a unit is refused.
`max_utilization` is judged by these numbers. To read many cases, make one `OpenCapacities(model, network, q)`
and call its `left(case, *, drained=None, capacities=())` for each. It prepares the installed capacities once,
and a case reads again only the links that lost some circuits.

Tasks, faults, groups, runs and time requests remember the model that they come from, because their rows mean
nothing in another. The calls that read such rows, including `resolve`, `process_faults`, the timers and
`attach`, refuse a record from another model or one made by hand, before they read any row. A model read again
from the same document counts as the same, and one with another seed does not.

### Campaigns of a time request

With [campaigns](language.md#campaigns), a time request names each element and value once and refers to them
by position:

| Name | Holds |
| --- | --- |
| `time.targets` | a `TimedTarget(kind, name)` for each element that the campaigns or the failures by value can take |
| `time.fields` | a `TimedField` for each field that campaigns set: in `values` all that it can have, with `None` for a field that is not written, in `initial` the position of the value of each target at zero, and in `forms` each value as events write it |
| `time.campaigns` | a `TimedCampaign` for each campaign, by `start`: its `targets`, the pairs of a field and a value in `set`, its `stages`, and in `judges` the positions in `time.groups` of the groups that judge each target |
| `CampaignStage` | `done`, `hold`, the plan for each target of the campaign in `plans`, the `rollback` as `Rollback(after, plans)` or `None`, and in `ordered` whether work takes the targets in the order of the stage |
| `time.maintenance` | also the plans that campaigns use, with `campaign` true. Each `TimedTask` of such a plan has its `target` |

`request.run_stages(study, run)` gives for a run the targets of each stage of each campaign, in the order of
the stages. `request.run_value_faults(study, run)` gives a `ValueFault` for each failure by value, with its
`target`, its `carriers`, the values at which it holds, and its `start`, `after` and `lasts`, already drawn.
`fault.at(start, end)` turns it into a `TimedFault` for the resolver.

`time.value_sources` tells what these failures are drawn from, with a `ValueSource` for each policy or set
under an item of `outages`. Its `form`, an `OutageForm`, has `start`, `after` and `lasts` as numbers or
distributions. Each `ValueCase` in `cases` is one combination of
values, named in `label`, with the `modes` of the policy and their cumulated weights in `bounds`. A mode has a
`ValuePick` for each of its sets: the `name`, the `targets` and `causes` that it can take, and either
`chances`, one for each, or `count`, how many are picked, with the logarithms of their weights in `weights`.

### Demand timelines

A time solver starts with the offers from `request.run_amounts(study, run)`. For demand that changes during
the run, `request.demand_timeline(study, run)` returns a `DemandTimeline`:

| Call | Returns |
| --- | --- |
| `next_change(after)` | the next moment at which demand can step, strictly after the given one, or `None` if there is none before the horizon |
| `changed_at(at)` | the addresses of the demands and sets whose scale steps then |
| `amounts(at)` | the exact offers of all demands in request order, also of those without leaves, before exclusions and rounding |

Moments can be read in any order, and each timeline keeps its own state. With `mean=True` it follows the means
instead of the draw. For each step after zero within the coverage, record one `demand_change` event for each
address of `changed_at`, with the element `{demand: address}`. The `demand_factors` of a run and
`request.offer_range()` describe the offers at zero.

A scheduler that forecasts a gate finds the moments at which its questions can change with
`request.next_gate_change(questions, after)`. It includes the draws of the questions themselves and returns
`None` if there is none before the horizon.

### What a time result must hold

A time solver returns a `TimeStudy(runs, records=captures)` for each study of the request, with a
`TimeRunResult` for each of its runs. The [tables of a run](#the-tables-of-a-run) list the fields. The
`context` names one planned run: both digests, the question, the study if it has a name, the case, and
`occurrence` for a draw or `control: true` for the undrawn control. If tasks are taken one at a time, `task`
is the identity from the request's state. The causes and the chance of a run are not repeated, because the
module takes them from the request, and an entry with a `case` is refused.

`attach` checks a run against its request and refuses the whole answer if they disagree. The horizon, units,
precision, `quiet_time` and controller are those of the request, and so is the resolution if it is fixed.
These rules apply to the rows:

- `loss` has a row for each leaf and `downtime` one for each demand in request order, both for the covered
  period. A demand with downtime has lost traffic.
- `delivery`, if kept, has constant rates in each leaf's interval. At any covered instant, sum the
  `offered + excused` of the rows of a demand's leaves that cover that instant, even if they have different
  endpoints. This is the demand's offer rounded up once to a whole number of `q`. A constant offer is
  in `request.run_amounts`. For a changing offer use `amounts(at)` of the run's
  [`DemandTimeline`](#demand-timelines). A demand without leaves, such as one from a node to itself, has no
  rows here, although `run_amounts` and the timeline still give its rate. `attach` checks the sum against the
  planned offers.
- A direction in `peak` names exactly one wire and its sending end, once. A run with empty coverage has no
  peak.
- The greatest share in `fullest` is `peak`, reached first at its `start` and by as many directions. If the run
  has load series, no direction in them is fuller, and no more of them are as full at one time than `ties` says.
  With the series of all links, their number at each time is `ties`. Without its model a document does not show
  whether a link is missing, so `read_answers` compares this number only with `model=`.
- `health` and `tasks` must agree with the events before the end of the coverage. All runs of a study have the
  same groups and plans, except those without a baseline, which have neither table.
- `campaigns` and `values` are derived from the events if you leave out both, and compared with them
  otherwise.

Use `int` or `Fraction` for times and amounts. A `float` keeps its exact binary value, so write
`Fraction("0.1234567890123456")` for this decimal: 13 Gb/s lost for that long is then exactly
1.6049382571604928 Gb. `TimeRunResult.record()` writes a run in the form of a document, without its load
series, whose directions only the study knows.

#### Events

Events at one instant are listed as they happened. A change of the network is in `change`. If several events
at an instant take effect together, one has the `change` and the others name its position in `batch`; it can
come before or after them. Only the reports `task_never_started`, `task_still_running` and `stop` can stand at
the end of the coverage. A run with a baseline reports `task_still_running` for each task under way there,
even if it stopped early. A task that ended earlier has a `task_end` at its start plus its `duration`. A task
whose time is up exactly at the end of the coverage counts as done, although no event can say so.

`build_results` and `read_results` check the shape of `element`, `cause`, `change`, `set`, `added` and
`removed` also in a run without `recovery`. A refusal gives the path of the field, and for a file its line and
column too.

`outage_start` and `outage_end` stand at the start and the end of the interval in their cause, also for an
outage at zero, and `attach` refuses one that the question does not have. For an
[announced outage](language.md#announced-outages), record an `outage_notice` at `known_from` for each cause,
before an `outage_start` of the same instant:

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

Leave out `end` if the repair is at the horizon or later. An outage that starts at the horizon or later has no
notice. A notice does not change the network, so it has no `change` and does not interrupt the quiet time.

The value that a job installs must be one that a campaign with this target gives or that the target had at
zero.

#### Captures

The solver's run is asked for tables at certain instants, which it records in `run.requested_tables`. An
instant outside the horizon is an error, and one that the run did not reach gets the reason why it stopped. A
captured table has the digest of the model and the `q` of the result in `offers.q`. `offers.rows` has a row
for each source of each expansion of each demand, even if it offers nothing. If `attach` cannot walk a valid
table, as with a pooled demand, it keeps the rest of the run, records the refusal as the `reason` for this
instant and leaves the table out of `records`.

#### Load series

`network.bind_loads(loads)` resolves which directions to record. `True` selects both directions of every wire,
and a tuple of link addresses those of the wires at each address, written exactly as in
`model.links.addresses`. The call returns a tuple with one `LoadRoster`, or `None` for `False`. It refuses a
network without a routing domain that holds every router. Give this tuple as `TimeStudy.scopes`, and one
`LoadSeries` with the same scope in the `loads` of each run. The rows are described under
[Load series](#load-series). `attach` and `project_answers` also check that:

- All studies and runs of the question have series, or none has.
- The intervals of each direction cover `run.covered` in order and without gaps, and neighbours with equal
  amounts are merged. With empty coverage there are no intervals.
- `value` and `capacity` are multiples of `q`, and `value` is at most `capacity`.
- `loop_intervals` are in order inside the coverage and do not overlap or touch.
- Loss rows are in the order of their place (`out`, `in_`, `at`), then of the direction or router address, the
  cause and the priority.
- Every sequence is a tuple, and every amount and time an `int` or a `Fraction`.

If the series grow too large, return `None` as `scopes` and `loads` in every study and run, and say why in
`Result.load_size_limit`. Its `context` is that of the run that exceeded the limit, or only the `model` and
`question` if the roster did.

### Maintenance gates

A gate asks static questions about each state that the scheduler forecasts, from now to the end of the work.
Ask them with `ask(model, name, base=case, at=moment)`, where `case` is the `EffectiveTimeCase` from
`resolve`, with the task that wants to start. The request has one plan state, the drains of the base. Its case
0 is the base alone, and the failures of the question are added to what is already down. A drawn question
draws independently of the run, even if the run has the same seed.

`at` gives the time at which demand is read, a nonnegative number in the time unit of the model. At the
closing moment of an interval, such as the horizon, `before=True` reads the demand just before it. The network
has the capacities of the base, so do not pass these to `open_capacities` again. Attributes that campaigns set
are read as at the start, and the time question refuses a gate whose answer could depend on them.

`ask` accepts a base only on the model that it was resolved on or an equal one, such as the same file read
again. The empty state fits every model. A time question cannot be asked on a base, and neither can a question
that writes `maintenance`, `forwarding.from`, `at`, or a `scale` from another question. The answer serves only
as evidence for the gate, and `project_answers` refuses it.

The gate callback of a scheduler returns a `GateResult`, a tuple with one entry for each question that blocks
the work, or an empty tuple:

| Call | Use it for |
| --- | --- |
| `gate_violations(answer)` | an answer that is `violated`. The entry has the question and each violation with its state, study and case. For `max_delay` it also has the counts `within`, `delivered` and `offered` |
| `gate_refusal_reason(name, error)` | a question without an answer. `error` is the `BoundRefused` from `attach`, or a `Refused` from `ask` or from a solver inside `request.answering()`. A refusal raised elsewhere, such as in `read_results`, names no question and is not accepted |
| `gate_reason(checks)` | the reason of a waiting task or a stopped run, `{kind: gate, checks: [...]}`. Add to each entry `at`, the exact instant of the state that it is about |

The entry for a `BoundRefused` has the coordinates and diagnostic of each failed case, with the `q` of the
gate question, which need not be that of the run: 20 units at `q: "1/2"` are 10 in the rate unit. Any other
refusal came before a case was measured and has the places in the model that it is about:

```json
{
  "kind": "gate_refused",
  "question": "operating/one-more",
  "message": "Write the address of one forwarding result. 'missing' names no result",
  "places": [["questions", "operating", "questions", "one-more", "forwarding", "table"]]
}
```

A place is a path of keys, with positions in lists as integers. Neither it nor the message has a file path or
a line, so two checkouts of a model give the same evidence. A place that starts with `results` and a name is
in that recorded table, and a member of a table declared with `count` has its index, as in
`[results, "cap[2]", model, digest]`. `places` is empty if the refusal is not about a written statement or is
about a value from `with_vars`; the message then names the variable.

A run with the status `gate_refused` has at least one refused question in its reason.

### Targets and changes in events

The target of a task on one of several wires is `{link: fan, ends: [A, B]}`, and that of a task on one
direction `{link: fan, from: A, to: B}`.

A `change` states only the parts that changed, and an empty part says that nothing is left in it. A hard drain
of B is `change: {drained: {hard: {nodes: [B]}}}`, and a soft drain stands under `soft`. The metrics and
last-resort marks that follow from a drain are not written. In the `links` of a change, `{links: fan}` stands
for all wires of a record. The document names each wire, with its ends if the address alone is not enough.

`attach` checks these records by the same rules as the document, and refuses an invalid event or reason with
its path in the document.
