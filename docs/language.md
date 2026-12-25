# The NetLab modelling language

This page is the reference of the language that NetLab models are written in, for anyone who writes or reviews model
files. Most parts say what a section of a model is for, list its fields in a table, give the exact rules and show a small
model with what the library reads from it. [Results and outcomes](results.md) covers the Python calls, the tables of a
model and the answers, and [known modelling limits](limits.md) lists what the language refuses and what to write
instead.

To try an example, save its YAML block under the name in the first line and run the Python code in the same folder.
Examples that import `ngraph` or run its command line need
[NetGraph](../README.md#calculate-delivery-with-netgraph), and those that import `netlab_sim` also need NetLab-Sim.

**Contents.** [1. A model file](#1-a-model-file) ·
[2. Records, families and blueprints](#2-records-families-and-blueprints) ·
[3. Addresses and selections](#3-addresses-and-selections) · [4. Nodes and links](#4-nodes-and-links) ·
[5. Links that hold links](#5-links-that-hold-links) · [6. The physical world](#6-the-physical-world) ·
[7. Rules](#7-rules) · [8. Domains and routing](#8-domains-and-routing) · [9. Demands](#9-demands) ·
[10. Failures and maintenance](#10-failures-and-maintenance) · [11. Questions](#11-questions) · [12. Bounds and the verdict](#12-bounds-and-the-verdict) ·
[13. Equipment and cost](#13-equipment-and-cost) ·
[15. Recorded forwarding tables](#15-recorded-forwarding-tables) · [16. Units](#16-units) ·
[17. Refusals](#17-refusals) · [19. Time questions](#19-time-questions)

## How to read a field table

The *Value* column says what a field holds. A *name* follows the rules of part 2, a *flag* is `true` or `false`, and a
*quantity* is a number of 0 or more, in the model's unit where it has one. An *address* names one element and a
*selection* names several (part 3).

The *Unwritten* column says what happens when the field is left out. The model may be refused, a default may apply, the
value may come from the holder or from a rule, or the fact is simply missing. A model with a missing fact is still
valid. Its tables show `Absent()` there, and a question or selection that needs the fact is refused, naming the field
and the elements.

Two words in the tables have a fixed meaning. A **defining** field shapes the records themselves, so it must be written
in the record or its blueprint. Most other fields state facts, which a rule can set as well, on the element types
listed in [part 7](#7-rules). A **held** field passes from a record to the records inside it: a record that does not
state its own value takes that of its nearest holder.

## 1. A model file

A model is one YAML file, which can use definitions from library files. It holds the sections below, and a section that
the model does not need is left out.

| Section | What it holds | Part |
| --- | --- | --- |
| `network` | `nodes` and `links`, the network tree | 4, 5 |
| `physical` | places and the elements that join them | 6 |
| `blueprints` | reusable contents that records take with `blueprint:` | 2 |
| `rules` | a list of rules that set facts on selected elements | 7 |
| `domains` | named sets of nodes, links and physical elements, for routing, shared failures and limits | 8 |
| `demands` | traffic demands and sets of them | 9 |
| `failures` | failure sets, policies and groups of them | 10 |
| `maintenance` | plans of work on selected elements, in phases | 10, 19 |
| `health` | what must be up, and what automation drains when it is not | 19 |
| `campaigns` | which values elements should get, in stages, and when to go back | 19 |
| `questions` | what to ask of the model | 11 |
| `components` | equipment, with prices and power | 13 |
| `results` | recorded forwarding tables, written by a producer | 15 |
| `units` | the units of rate, length and time, and the engine's resolution | 16 |
| `vars` | named values, read as `$name` | 2 |

**Libraries.** A library holds only `blueprints`, `components` and its own `vars`. It is named in the call that reads
the model, `read_model("model.yaml", libraries=["lib.yaml"])`. Each name is defined once among the model file and its
libraries, and a second definition is refused (`stated-twice`). An alternative design is another model file, which can
share the same libraries.

**Keys.** A record takes only the keys that its section declares, and any other key is refused (`unknown-key`). Your own
data goes under `attrs`. A dotted key stands for a nested map, so `attrs.role: leaf` means `attrs: {role: leaf}` in a
record, in a `match` and in the `set` of a rule. Names and the keys of tags are text, so a key that YAML would read as
a number has to be quoted: `attrs: {'10': x}`.

**Values.** Versions 1.1 and 1.2 of YAML read some unquoted values differently, and the reader refuses these instead of
choosing one meaning. Among numbers they include `1e3`, `1.0e3`, `1e+6`, `1_000` and `012`, which can be written with
plain digits or in the form `1.0e+3`. For flags, write `true` or `false` in place of `yes`, `no`, `on` and `off`. Quote
any of these if you mean text, and always quote a date. `null` and an empty value state nothing, so they are refused
too: leave the key out.

**YAML syntax.** Anchors, aliases and the merge key `<<` are refused, since blueprints, libraries and `vars` serve the
same purpose. Indent with spaces, not tabs. In a flow map with unquoted keys, put a space after each colon, as in
`{nodes: {n: {}}}`. JSON is accepted as well, with or without spaces.

Three details matter mainly to programs that write models. A key written before a colon on the same line can have at
most 1,024 characters, counting its quotes. A character such as `🌐` has to be written as itself or as `"\U0001F310"`,
because the pair of surrogate escapes that JSON writers often produce for it (`"\ud83c\udf10"`) is refused, as are
surrogates in the strings given to `build_model`. In Python, `json.dumps` writes the character itself with
`ensure_ascii=False`. A `%YAML` directive can name version 1.1 or 1.2.

This model writes a capacity in one of the refused forms:

```yaml
# spelling.yaml
network:
  nodes: {a: {}, b: {}}
  links:
    l: {ends: [a, b], capacity: 1e3}
```

```python
from netlab_model import Refused, read_model

try:
    read_model("spelling.yaml")
except Refused as error:
    for refusal in error.refusals:
        print(refusal.rule, refusal.places[0])
        print(refusal.message)
```

```text
type spelling.yaml:5:33
a plain scalar read differently by YAML 1.1 and 1.2: '1e3'. Write the number as YAML 1.2 reads it (`1000`, `1.0e+3`), or quote it for text
```

The refusal gives its rule (`type`), the file, line and column of the value, and what to write. With `1000` the model is
read.

**Building many models from a program.** A program that builds many similar models can do so inside
`with build_session():`. There, `write_model(model, compact=True)` reuses the text of sections that have not changed. As
a safeguard, the library assembles every 32nd model that a process builds in its sessions a second time from the same
input, and compares the tables, places, written output, digests and refusals of the two. A difference raises
`BuildMismatch`, which names the stage where it was found. It derives from `BaseException`, so that it stops the run even
if the program catches the ordinary errors of a single build. Set `NETLAB_CHECK_EVERY_BUILD=1` to compare every model,
for example in CI.

## 2. Records, families and blueprints

Most sections map names to records. `network` groups `nodes` and `links`, `rules` is a list,
`units` holds settings and `vars` holds named values.

**Names.** A name is not empty, holds no white space and none of `/ . [ ] $ * ~ ,`, and is none of `match`,
`nodes`, `links`, `network`, `physical`, `blueprints`, `rules`, `domains`, `demands`, `failures`,
`maintenance`, `health`, `campaigns`, `questions`, `components` and `results`. `units` and `vars` hold settings and values, not records,
so both are allowed as names (`nodes: {units: {}, vars: {}}`).
A record that states nothing is `{}` (`edge: {}`); `edge:` alone is null and refused.

**Holding.** A record holds records of its own section under a holding key. What is held is addressed through its
holder (`DC2/hall[1]/rack[2]`), lies inside it, and fails with it. Detail is added by writing deeper, in the same
records.

| A record of | holds under |
| --- | --- |
| `network.nodes` | `nodes`, `links` |
| `network.links` | `links` (part 5) |
| `physical` | `physical` |
| `domains` | `domains` |
| `demands` | `demands` (a set) |
| `failures` | `failures` (a group) |
| `questions` | `questions` (a group) |
| `components` | `components` |
| `blueprints` | whatever its instance may hold |

Under a holding key, each name's value is a record (a map). An empty map, `nodes: {}`, holds none. Any other value
there (an address, a list, a map with `match`) is refused: write each held record under its name, or use a domain
to group records that exist (part 8).

**Common fields.** These apply to nodes, links, physical elements, domains, demands, failures, questions,
components and results.

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `attrs` | free tags: a map of text keys to text, numbers, flags, lists or maps | none | read only by selections; `attrs.kind` is the record's sort by convention |
| `count` | whole number | one record | **defining**; `count: n` makes members `name[1]` to `name[n]`; `count: 0` makes none; a negative count is refused |
| `expand` | `{vars: [{i: [1, 2]}], mode: cartesian}` or `mode: zip` | none | **defining**; makes one member per row of its columns |
| `blueprint` | a blueprint's name | none | **defining**; the record takes the blueprint's inside |
| `params` | a map from a field's dotted path to its value | none | **defining**; on a blueprint, its defaults; on an instance, its own values |

**Families and members.** `count` and `expand` make a family of members. A key with an index is those members' own
record, merged with the family's: `'leaf[3]'`, a range `'leaf[1..2]'`, or a counting form (part 3). A key naming no
member is refused. A member record may state a field the family leaves out, take its own `blueprint`, or give its own
value for a fact the family states: with `leaf: {count: 4, hardware: {component: X}}`, the record
`'leaf[3]': {hardware: {component: Y}}` upgrades that member. A defining field (`count`, `ends`, a demand's `rate`)
must agree between the family and its member. A value the family takes from its blueprint is changed for one member
through a parameter: the blueprint writes it in its `params` rather than its body, and the member gives its own
`params` (below). A rule's value must agree with the family's and the member's.

**`expand`.** `vars` is a list of columns, each `{<name>: <values>}`. A column is a list of names or whole
numbers, or a selection with `group_by` that takes the distinct values of its field. The written order of the
columns fixes the order of the addressing indices. `mode: cartesian` (the default) takes every combination.
`mode: zip` pairs the columns position by position. `pod: {expand: {vars: [{site: [east, west]}]}}` makes
`pod[east]` and `pod[west]`. `count: n` beside a zipped `expand` or a single column copies each row n times, adding
1 to n as its last index.

**Variables.** A whole field value such as `metric: $max-metric` reads the named value. A name from `vars` may
also fill one part of an address pattern, such as `'spine[$k]'`, `'$site/leaf'` or `'$x[$b]'`, if that part does
not bind or relate a variable. The address position decides what number or text it accepts. A list or map can supply
a whole field but cannot fill part of an address. An `expand` column can also supply a whole field value, as in
`set: {length: $km}`.

A member record's key such as `'plane[$p]'` binds the member's number for everything under it. A member key or an
`expand` column may not bind a name also visible in `vars`. The same conflict is refused in a rule selection, a
counting form or an index variable shared by both ends of a link. `binding-conflict` names both the binding and the
definition in `vars`. Rename one of them.

`count` alone binds no variable. An index variable written at both ends of a link and not bound above
relates them. For example, `ends: ['a[$i]', 'b[$i]']` makes `a[1]`-`b[1]` and `a[2]`-`b[2]`, and no pair with
different indices (part 4). Uses outside a binding or end relation can read the same name from `vars`, even twice
in one record. For example, one `$k` can name a link's end and the key for that end's capacity. A read with no
binding is refused (`unbound-variable`).

**Blueprints.** A blueprint is a named inside. `blueprint: B` gives a record everything `B` holds, read from the
instance, so a blueprint means the same wherever it stands. `params` on the blueprint gives defaults for its own
fields by dotted path (`params: {leaf.count: 2}`), in place of a value in its body: a parameter never fills a field
the body states, though it fills one the body writes `required`. `params` on an instance, or on one member of a family
of instances, overrides them. A field written `required` in a blueprint is a gap each instance fills, by a parameter
or in its own record; one left unfilled is refused, naming the instance. A parameter fills only a field the
blueprint's `params` declare, and never builds a name; one they do not declare is refused. A nested blueprint's
parameter is given by the nested instance's own `params`.

**Libraries and `vars`.** Top-level `vars` maps each name to a number, text, flag, list or map. A model reads its
own definitions and those of its libraries. A library reads only its own definitions, with no reads into the model
or another library. There is one definition per name across the files. Pass a per-instance value to a blueprint
through `params`. Definitions cannot read variables or do arithmetic. An unused definition is allowed.

A value is checked as if written where it is read. A refusal names the variable when its read can be traced from the
refused field or record, including at `ask`. A later check that names a different record, such as a node whose prefix
metric came from its routing domain, may not name the variable. A refusal attributed to a `with_vars` replacement
names the argument rather than a file position.

A library also defines `blueprints` and `components` for the models that read it. The writer includes the
libraries' definitions, keeps `vars` and `$name` references, and writes the same bytes after reading its own
output. It does not keep source whitespace, comments or YAML style. Printable text such as `Москва`, `漢字` and
`café` stays literal. The writer emits `🌐` as `"\U0001F310"`. The emitter can also change the layout of long
keys and the wrapping of long quoted strings. The exact UTF-8 output determines the answer's document digest.

This model takes a pod blueprint from a library, upgrades one leaf of the second pod, and makes one edge router a
site with `expand`:

```yaml
# pods-library.yaml
vars:
  leaf-tags: {attrs.role: leaf}
  edge-role: edge
blueprints:
  Pod:
    params: {leaf.count: 2}
    nodes:
      spine: {}
      leaf: $leaf-tags
    links:
      up: {ends: [leaf, spine], capacity: 100}
components:
  Switch: {capex: 9000}
  BigSwitch: {capex: 15000}
```

```yaml
# pods.yaml
network:
  nodes:
    pod: {count: 2, blueprint: Pod}
    'pod[2]':
      params: {leaf.count: 3}
      nodes:
        'leaf[3]': {hardware: {component: BigSwitch}}
    edge: {expand: {vars: [{site: [east, west]}]}, attrs.role: $edge-role}
```

```python
from netlab_model import read_model

model = read_model("pods.yaml", libraries=["pods-library.yaml"])
nodes = model.nodes
rows = range(len(nodes))
for address, role, component in zip(
    nodes.address(rows),
    nodes.column("attrs.role").decode(rows),
    nodes.column("hardware.component").decode(rows),
):
    print(address, role, component)
print(len(model.links), "links")
variant = model.with_vars({"edge-role": "border"})
print(variant.nodes.column("attrs.role").value_at(0))
```

```text
edge[east] edge Absent()
edge[west] edge Absent()
pod[1] Absent() Absent()
pod[1]/leaf[1] leaf Absent()
pod[1]/leaf[2] leaf Absent()
pod[1]/spine Absent() Absent()
pod[2] Absent() Absent()
pod[2]/leaf[1] leaf Absent()
pod[2]/leaf[2] leaf Absent()
pod[2]/leaf[3] leaf BigSwitch
pod[2]/spine Absent() Absent()
5 links
border
```

The second pod's parameter makes three leaves, so the pods hold 2 + 3 uplinks. `edge[east]` and `edge[west]` are
addressed by their column's values. `Absent()` marks a field no
statement gives. Tables list rows in the order of addresses (part 3).

## 3. Addresses and selections

An address is a path in a tree. It can name one element, a family or a pattern of members.
A selection can further filter the matches. Fields that require a single address say so.

**An address is read from the holder.** In a record held by another, a name is looked up among the holder's records;
a leading `/` reads from the root of the section. There is no search outward: a name missing where the lookup starts
is refused even where the root has it. Top-level rules, failure sets and demands read from the root, and so does a
reference into another section (a node's `location`, a question's `demands`, a domain's `nodes`).

**Steps.** An address is steps joined by `/`:

| Step | Names |
| --- | --- |
| `edge` | the record `edge`; for a family, every member |
| `edge[3]`, `edge[1..2]` | a member by its number, or a range of members, in increasing order |
| `pod[east]`, `long[north][a]` | an `expand` member by its values; once brackets are written, every coordinate is written |
| `long[north][*]` | every member with `north` as its first value |
| `rack[group 2 of size 4]` | the second group of four consecutive members (4 must divide the count) |
| `rack[position 1 in cycles of 2]` | the members at position 1 of each cycle of two (the last may be short) |
| `$k`, `edge[$k]` | a bound variable (part 2) |
| `*` | every record at this level, whole |
| `**` | everything the field can take, at any depth below |

`**` draws what its place can take: the leaves at a link's or a demand's end; under a failure set, the links that
forward, the leaf nodes, the domains with a `failure` facet and every physical element; any record in a rule or a
domain.

**A selection** is `{<section>: <address, list or selection>, match: <condition>}`. A field that takes one section
may omit its section key. A selection that writes only `match` then reads every element of that field's section.
A string is an address, never a regular expression. A field that takes a single element refuses a selection that
names more than one or names an element of the wrong kind.

**Selecting one direction.** In a failure set, a maintenance selection or an exclusion,
`{links: ab, from: a}` selects only the direction that
leaves `a`. Resolve the links and apply `match` first. The sending node must be an end of every link
that remains. Other fields that take whole links refuse the directional selection. A whole wire can
still be identified by its record and both concrete ends.

**Conditions.** `match` maps a field's path to a condition, and all must hold; a list of such maps holds when one does.
Comparisons on `capacity` or `metric` require one numeric value on every link being filtered.
A value written by direction is refused in a comparison, and a match cannot read inside its map.
Use `exists` to test whether the whole field is present.

| Condition | Holds when |
| --- | --- |
| `v` | the field's whole value equals `v`; on an address field, the value is at or inside `v` |
| `[v, w]` | the value is one of the items |
| `{not: c}` | `c` does not hold |
| `{'<': n}`, `{'>': n}`, `{'<=': n}`, `{'>=': n}` | a number compares; the operator is quoted |
| `{contains: v}` | a field holding several values holds `v` (never part of a text) |
| `{exists: b}` | the field is there (`true`) or not (`false`) |

A path walks fields with `.`, through a reference into the record it names (`location.attrs.kind`), and over a list of
references, holding when it holds of all (`segments.attrs.owner: x`). On `ends`, the condition holds when each end is
at or inside one of the two, either way round. A field that is not there fails every condition but `{exists:
false}`. `match` reads a declared field, a derived column such as `forwards`, or a tag; any other path is refused
(`invalid-condition`).

**Nothing found.** An address without `*` or `**` that names no declaration is refused (`name-does-not-resolve`).
A selection that must match at least one element is refused if empty (`selection-finds-nothing`). A `*` step over
a branch with no next step skips that branch. A comparison on an unstated `length` is refused, naming the elements.

An out-of-service element can be left out of the model. A network without it is another model.

From Python, `select(model, selection)` takes a selection with its section key and gives the rows it names:

```yaml
# sites.yaml
network:
  nodes:
    east:
      attrs.region: eu
      nodes:
        spine: {count: 2, attrs.role: spine}
        leaf: {count: 4, attrs: {role: leaf, tags: [gold]}}
    west:
      attrs.region: us
      nodes:
        spine: {count: 2, attrs.role: spine}
        leaf: {count: 2, attrs.role: leaf}
```

```python
from netlab_model import read_model, select

model = read_model("sites.yaml")
for selection in (
    {"nodes": "*/spine"},
    {"nodes": "east/leaf[group 2 of size 2]"},
    {"nodes": "**", "match": {"attrs.tags": {"contains": "gold"}, "attrs.role": "leaf"}},
    {"nodes": "*", "match": {"attrs.region": "us"}},
    {"nodes": "**", "match": [{"attrs.role": "spine"}, {"attrs.region": "us"}]},
):
    print(model.nodes.address(select(model, selection).rows))
```

```text
['east/spine[1]', 'east/spine[2]', 'west/spine[1]', 'west/spine[2]']
['east/leaf[3]', 'east/leaf[4]']
['east/leaf[1]', 'east/leaf[2]', 'east/leaf[3]', 'east/leaf[4]']
['west']
['east/spine[1]', 'east/spine[2]', 'west', 'west/spine[1]', 'west/spine[2]']
```

The last selection keeps the spines and `west`, whose region is `us`. A Python selection that finds nothing gives
no rows. An address that does not resolve is refused.

`failure_pool(model, selection)` returns `Rows` in the same form as `select`, but applies the
[failure set's selection rules](#10-failures-and-maintenance), including refusing an empty pool unless called
with `allow_empty=True`.

## 4. Nodes and links

The network is one tree of nodes, written under `network.nodes`, and the links between them, written under
`network.links` or inside the node that holds both ends. An address says what an element is in the network, never
where it stands: where a node stands is its `location` (part 6).

**Only leaves carry traffic.** A node that holds nodes, and a link that holds links, forwards nothing. The ends of a
forwarding link, of a demand and of a `max_flow` question are leaves; naming a holder there is refused
(`names-holder`), and the message lists its leaves.

**Node fields** (`network.nodes`; holds `nodes` and `links`):

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `location` | address of a physical place | none: stands in no place | **held**: a held node stands where its holder does unless it states a finer place inside it (part 6) |
| `requires` | `{min_up: [{physical: ..., limit: n}]}` | stays up whatever fails elsewhere | how many physical elements, such as power feeds, must be up for the node to be up ([part 6](#what-a-node-requires)) |
| `hardware` | `{component: C, count: n, default_optic: O}` | none | on a leaf only; the node's platform and the optic its links' ends take where a link names none (part 13) |
| `local_repair` | flag | refused where an answer depends on it | before recomputation, the router drops a member that leaves over a failed link of its own from its group, and splits traffic over the remaining members. The group holds ECMP or WCMP next hops, or the LSPs of a tunnel head |
| `asn` | whole number from 1 to 4294967295 | refused where the node routes by `bgp` | the node's AS number (part 8) |
| `switchover` | flag | refused where an answer depends on it | the tunnel head moves traffic from an LSP that failed beyond its first link to the live LSPs of its mesh (RFC 4427) |

Write either flag as `true` or `false` on a node under `network.nodes`. They matter only when traffic uses
forwarding installed before a visible failure (part 11). A failed first link of an LSP is the head's own link and
belongs to `local_repair`. A failure further along belongs to `switchover`. No failure is covered by both. An answer
needs `local_repair` where a router's group holds a member over a failed link of its own beside another member, and
`switchover` where a head sends traffic into an LSP that failed further along, even its last.
Routing that computes on the case already goes around the failed element, and neither fact reacts to a
`drop` failure (part 10). If a question needs an unwritten fact, the solver refuses it with `missing-fact`,
naming the node and the fact. One rule can set both flags on all nodes.

```yaml
# reactions.yaml
network:
  nodes: {head: {}, other: {}}
rules:
  - {nodes: '**', set: {local_repair: true, switchover: true}}
```

```python
from netlab_model import read_model, resolved_network

network = resolved_network(read_model("reactions.yaml"))
print(network.node_local_repair, network.node_switchover)
```

```text
(True, True) (True, True)
```

Local repair removes members from the installed group. It does not choose a backup hop outside that group
(a loop-free alternate). If every first link of a head has failed, its traffic is lost on them. A head with
`switchover: true` and no live LSP left drops at the head. With `switchover: false`, the head keeps sending and
traffic is lost at the break. For example, a head splits 40 over two LSPs and writes `local_repair: true` and
`switchover: false`. If the first link of one LSP fails, all 40 take the other. If its second link fails, 20 are lost.

Derived columns: `is_leaf`, `forwards`. Writing `forwards` is refused.

**Link fields** (`network.links`; holds `links`):

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `ends` | two selections of nodes | a held link's are its holder's; else refused | **defining**, **held**; unordered; a forwarding link joins leaves; a holder can also name node holders |
| `capacity` | quantity in the rate unit, or a map by sending end | refused on a forwarding link | a scalar applies to both directions; a holder's is the sum of what it holds (part 5) |
| `metric` | whole number, or a map by sending end | 1 | **held**: a held link takes its holder's |
| `delay` | nonnegative number, or a map by sending end, in the time unit | its carriers' shared delay, else its holder's | measured one-way propagation delay. See [Propagation delay](#propagation-delay). |
| `via` | address of a carrier, or a map of carriers to circuit counts | none | one physical carrier or several in circuits (part 6) |
| `hardware` | one `{component, count, exclusive}`, or a map by end | none | on a forwarding link only; the optics at its ends (part 13) |

Derived columns and relations: `member` (the link record that made it), `end_a`, `end_b`, `held_by`, `forwards`,
`runs_over` (part 6), and the routing pair `pair_a`, `pair_b`, `pair_reason`, `pair_owners`,
`pair_names_a`, `pair_names_b` (part 8).

**What a link record makes.** Its two ends make one link for each unordered pair of different nodes, one from
each end, once however the ends overlap. A forwarding link joins leaves: `ends: [leaf, spine]` over two leaves and
two spines makes four links, and `ends: [x, x]` over a family joins every pair of its members once. A holder can
also name node holders (part 5). A record that makes no link (both ends the same single node) is refused.
A link record joins what lies inside its node: a link between two sites is written in a holder of both,
`network.links` for sites. `count: n` on a link record makes members `name[1]` to `name[n]`, each joining every
pair its ends make. `name[i]` names member i's links.

**Variables at both ends.** A variable written at both ends relates them, making links only where it agrees:
`ends: ['a[$i]', 'b[$i]']` joins `a[1]` with `b[1]` and `a[2]` with `b[2]`. Where the ends share a variable, every
operand of both ends writes it.

To pair two sets one to one, write a shared index or a shared fact at their ends. For example,
`ends: ['l[position $i in cycles of 2]', 's[$i]']` matches each pair of indices.

**Nodes without a pair.** When shared variables leave selected nodes without a different node at the
other end, Model reports `unpaired-link-ends` in `model.warnings`. Each `UnpairedLinkEnds` names the
record and the variables and contains an `UnpairedEnd` for each affected end. For example, `['a[$i]', 'b[$i]']`
over six `a` nodes and four `b` nodes leaves `a[5]` and `a[6]` without a pair. An explicit range in
a selector limits which nodes are counted. The comparison uses the full tuple of shared variables,
including values captured by counting forms such as `position`. Values already bound by `expand`
and node field conditions restrict the selection before pairing.

Each written `ends` has one warning, even when both ends have missing pairs or a blueprint repeats
the record. The warning counts affected instances. Each end's counts include the instances affected at
that end. Other link records do not affect these counts. A record that makes no link is still refused.
Warnings describe the build and are separate from its network and answers.

**Values by direction.** A scalar `capacity` or `metric` holds for both directions. A map gives each
sending end its own value. Write an address for each end. A key that is not an end and a map that leaves
an end out are refused. A record that makes several wires can use concrete end addresses or the
addresses and variables used in its ends. For example, `{leaf: 10, spine: 40}` applies to every wire
with one end from each family. A rule reads keys the same way, over the union of the links it
selects. It can write an address from the root or use an end or variable of the selected record.
Each wire takes its own values. A key that names both ends of a wire, or no end of any selected
wire, is refused. A direction with capacity 0 is excluded from routing in that
direction.

**Naming a link.** The address of a record names its links. A directed reference `{link: ab, from: a}`
identifies the direction from `a`. To name one wire of a record that makes several, give both ends,
as in `{link: up, from: 'leaf[1]', to: 'spine[2]'}`. If a reference fits several wires where one is
required, the refusal lists the matching wires. Display text such as `up (leaf[1], spine[2])` is not
an address. Two records joining the same pair give two separate links.

```yaml
# fabric.yaml
network:
  nodes:
    leaf: {count: 2}
    spine: {count: 2}
    a: {count: 2}
    b: {count: 2}
  links:
    up: {ends: [leaf, spine], capacity: 100}
    pairs: {ends: ['a[$i]', 'b[$i]'], capacity: 10, metric: 5}
```

```python
from netlab_model import read_model

model = read_model("fabric.yaml")
links = model.links
rows = range(len(links))
print([links.identity(row) for row in rows])
print(links.effective("metric").value.decode(rows))
```

```text
['pairs (a[1], b[1])', 'pairs (a[2], b[2])', 'up (leaf[1], spine[1])', 'up (leaf[1], spine[2])', 'up (leaf[2], spine[1])', 'up (leaf[2], spine[2])']
[5, 5, 1, 1, 1, 1]
```

`up` makes four links, one for each leaf and spine; `pairs` makes two, where `$i` agrees. The unwritten metric is 1.

A satellite wire carries only downlink, while a second wire has a different routing metric at each end.

```yaml
# directions.yaml
units: {resolution: 1}
network:
  nodes: {SAT: {}, GW: {}, X: {}, Y: {}, Z: {}}
  links:
    sat-down: {ends: [SAT, GW], capacity: {SAT: 100, GW: 0}}
    te-asym: {ends: [X, Y], capacity: 100, metric: {X: 10, Y: 30}}
    xz: {ends: [X, Z], capacity: 100, metric: 10}
    zy: {ends: [Z, Y], capacity: 100, metric: 10}
domains: {net: {nodes: "**", forwarding: {routing: shortest_paths}}}
demands:
  down: {source: SAT, destination: GW, rate: 150}
  up: {source: GW, destination: SAT, rate: 10}
  x2y: {source: X, destination: Y, rate: 50}
  y2x: {source: Y, destination: X, rate: 50}
questions:
  fit: {type: placement, demands: '**'}
```

```python
from netlab_model import ask, read_model

model = read_model("directions.yaml")
network = ask(model, "fit").network
for i, row in enumerate(network.link_rows):
    ends = model.nodes.address([network.a[i], network.b[i]])
    capacities = {ends[0]: network.capacity.from_a.value_at(i), ends[1]: network.capacity.from_b.value_at(i)}
    metrics = {ends[0]: network.metric.from_a.value_at(i), ends[1]: network.metric.from_b.value_at(i)}
    print(model.links.address([row])[0], capacities, metrics)
```

```text
sat-down {'GW': 0, 'SAT': 100} {'GW': 1, 'SAT': 1}
te-asym {'X': 100, 'Y': 100} {'X': 10, 'Y': 30}
xz {'X': 100, 'Z': 100} {'X': 10, 'Z': 10}
zy {'Y': 100, 'Z': 100} {'Y': 10, 'Z': 10}
```

With shortest-path routing, SAT can send 100 of the offered 150 and GW has no route to SAT. X sends 50
over the direct wire of metric 10. Y sends its 50 via Z at a total metric of 20 rather than using the
direct wire at metric 30.

## 5. Links that hold links

A link that holds links stands for what it holds: a site link holding its wires, a bundle holding its members. It
forwards nothing; its held links carry the traffic.

- Each link a holder makes holds those held links whose ends lie inside its own ends. A held link inside none of
  them is refused; one inside two is refused.
- A held link's ends are read from the holder's node, as any link written there. Both a holder and its held
  links can use `match` in their end selections.
- The holder's `capacity` is the sum of what it holds (0 where it holds none). A holder writes no `capacity`.
- A held link that writes no `metric` takes its holder's, 1 where neither writes one.
- A holder's `via` names one carrier, never circuit counts.
- A rule names held links by their path (`dc1-dc2/wan`). A rule naming the holder whose `match` only its held links
  meet is refused.

Directional capacities are summed by their corresponding holder ends. An inherited directional metric
follows the same correspondence. Where both child ends lie inside both holder ends, that correspondence
may not be unique. For example, a holder `h` with ends `A` and `A/B` can contain the wire
`A/B/r`–`A/B/s`. Scalar facts and whole-link failures still work. If the wire has capacities
`{A/B/r: 100, A/B/s: 5}`, the model is refused because the holder's 100 could belong to either end.
The same applies if the holder writes `metric: {A: 10, A/B: 30}` and the wire inherits it.
A failure `{links: h, from: A}` is refused even when the facts are scalar, because it does
not identify which direction of the wire goes down. Name that wire and its sending end instead.

```yaml
# nested-holder.yaml
network:
  nodes:
    A: {nodes: {B: {nodes: {r: {}, s: {}}}}}
  links:
    h:
      ends: [A, A/B]
      metric: 20
      links:
        wire: {ends: [A/B/r, A/B/s], capacity: 100}
failures:
  cut: {links: h}
```

```python
from pathlib import Path

import yaml

from netlab_model import Refused, build_model, read_model

model = read_model("nested-holder.yaml")
print(model.links.effective("capacity").value.decode([0, 1]))
for fact in ("capacity", "metric", "failure"):
    document = yaml.safe_load(Path("nested-holder.yaml").read_text())
    holder = document["network"]["links"]["h"]
    if fact == "capacity":
        holder["links"]["wire"]["capacity"] = {"A/B/r": 100, "A/B/s": 5}
    elif fact == "metric":
        holder["metric"] = {"A": 10, "A/B": 30}
    else:
        document["failures"]["cut"]["from"] = "A"
    try:
        build_model(document)
    except Refused as outcome:
        print(fact, outcome.refusals[0].rule)
```

```text
[100, 100]
capacity ambiguous-ends
metric ambiguous-ends
failure ambiguous-ends
```

A link's capacity has two columns. `links.column("capacity")` shows what is written: `Absent()` where
a link writes no capacity. `links.effective("capacity")` gives a holder's sum or the forwarding wire's
capacity, with a map keyed by sending-end address for directional values. In a case a link in circuits
keeps the live share of each direction's capacity. Read `effective` for computation.

```yaml
# holder.yaml
network:
  nodes:
    dc1: {nodes: {r: {count: 2}}}
    dc2: {nodes: {r: {count: 2}}}
  links:
    dc1-dc2:
      ends: [dc1, dc2]
      metric: 20
      links:
        wan: {ends: ['dc1/r[$i]', 'dc2/r[$i]'], capacity: 100}
```

```python
from netlab_model import read_model

model = read_model("holder.yaml")
links = model.links
rows = range(len(links))
print([links.identity(row) for row in rows])
print(links.column("capacity").decode(rows))
print(links.effective("capacity").value.decode(rows))
print(links.effective("metric").value.decode(rows))
print(links.column("forwards").decode(rows))
```

```text
['dc1-dc2 (dc1, dc2)', 'dc1-dc2/wan (dc1/r[1], dc2/r[1])', 'dc1-dc2/wan (dc1/r[2], dc2/r[2])']
[Absent(), 100, 100]
[200, 100, 100]
[20, 20, 20]
[False, True, True]
```

## 6. The physical world

The physical world is a second tree, under `physical`: the places things stand in (sites, buildings, rooms, patch
panels) and the elements that join two places (fibre paths, routes, rails, segments). A node stands at a place by
its `location`; a link runs over an element by `via`. These are the only references between the two
trees. A network can omit `physical` when it needs no locations or carriers.

**Physical element fields** (`physical`; holds `physical`):

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `ends` | two addresses of places | the chain's or the holder's | **defining**, **held**; an element with ends joins them, one without is a place |
| `segments` | ordered list of addresses | none | what the element consists of, end to end; a gap, a branch or a ring is refused (`broken-chain`) |
| `length` | quantity, in the unit of length | derive from its segments or inherit from its holder | a chain writes a total only if a segment has no length, and the total must cover the measured segments |
| `delay` | nonnegative number in the time unit | derive from its pieces | measured one-way delay of an element with ends |
| `delay_per_length` | nonnegative number in time units per length unit | the nearest holder's, if stated | coefficient for the medium. No default. |
| `hardware` | `{component: C}` | none | priced by `capex` or by length at `capex_per_length` (part 13) |

Derived columns: `end_a`, `end_b`.

**Inside.** What an element holds lies inside it. A carrier has ends, its own or those of its chain or holder.
A record without ends is a place. A `via`, a key of its map, and an entry of `segments` name a carrier with ends
(`wrong-kind` if they name a place).

**`segments`.** Each address in a list written in a record or set by a rule must find one carrier per element
using that list. Several distinct matches cause `names-two`. An empty result, for example when naming a
family with `count: 0`, causes `selection-finds-nothing`. To use several members of a family in one chain,
list their addresses in order.

**`location`.** A node stands at its own location or, if unwritten, its holder's. A node fails with that place or
any place that holds it, not with a place inside it. A node with no location stands nowhere.

**`via`.** Name the element the link runs over. A carrier with carriers inside it is refused (`names-two`), with
their names. Each node at the link's ends needs a location. Its location and the carrier end must be the same
place, or one must hold the other (`end-outside-carrier`).

**Circuits.** `capacity: 75, via: {path-a: 2, path-b: 1}` states three circuits, each carrying an equal share of 25.
When `path-a` fails, the link keeps 25. A key names one carrier with ends and may use the record's variables.
A `via` map needs at least one positive count unless `capacity` is 0. Nonzero capacity with all counts zero is
refused (`rule-refused`).

**Length.** A link has no length of its own. For one carrier, use
`{links: '**', match: {via.length: {'>': 5}}}`. For circuits, select the carriers themselves.

**Shared fate.** A thing fails with what holds it. A carrier fails with a place at either end or with any of its
segments. A carrier that holds carriers fails when they all fail. A link fails with its carrier, and a failure
domain fails its members (part 8). A node also fails when too few of the elements it
[requires](#what-a-node-requires) are up.

Two sites joined by two fibre paths, one of them holding two rails. Link `main` runs over one rail; link `spare` runs
in three circuits, two over the other rail and one over the second path:

```yaml
# physical.yaml
physical:
  DC1: {attrs.kind: site}
  DC2: {attrs.kind: site}
  path-a:
    ends: [DC1, DC2]
    length: 40
    physical:
      rail: {count: 2}
  path-b: {ends: [DC1, DC2], length: 55}
network:
  nodes:
    r1: {location: DC1}
    r2: {location: DC2}
  links:
    main: {ends: [r1, r2], capacity: 100, via: 'path-a/rail[1]'}
    spare: {ends: [r1, r2], capacity: 75, via: {'path-a/rail[2]': 2, path-b: 1}}
failures:
  cut-a: {physical: path-a}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands:
  d: {source: r1, destination: r2, rate: 150}
questions:
  fit: {type: placement, demands: d, failures: [cut-a]}
```

```python
from netlab_model import ask, read_model

model = read_model("physical.yaml")
links = model.links
rows = range(len(links))
print(links.effective("capacity").value.decode(rows))
cases = ask(model, "fit").studies[0].cases
for case, circuits in enumerate(cases.circuits):
    down = links.address(cases.links.targets_at(case))
    lost = [
        (links.address([wire])[0], model.physical.address([carrier])[0], count)
        for wire, carrier, count in circuits
    ]
    print(case, down, lost)
```

```text
[100, 75]
0 [] []
1 ['main'] [('spare', 'path-a/rail[2]', 2)]
```

Cutting `path-a` takes both rails: `main` is
down, and `spare` keeps one circuit of three, 25. Case 0 is the healthy network; part 10 says how cases are made.

### What a node requires

A `location` is one place, and the node fails with it. A router with two power feeds stays up while either works. Write
what it needs in `requires`: each item of `min_up` selects physical elements, and at least `limit` of them must be up.
Otherwise the node is down, with all it holds and all its links.

`limit` is a whole number or a share, which rounds up: 2 of three feeds, or `60%`, which is also 2. All items must
hold. Addresses are read from the root of `physical`, unlike a bound of a [health policy](#health-policies), which
selects inside its group. An empty selection, or a limit above its size, is refused.

The feeds are checked after every physical consequence, so a feed that fails with its room counts. Only `down` counts: a
`drop` failure takes no power. The node takes no feed with it.

Router `x` needs one feed of two. Feed A fails on [1, 6) and an electrician works on feed B on [4, 8):

```yaml
# power.yaml
units: {time: s, rate: Gb/s, resolution: 1}
vars: {feeds: 1}
physical: {A: {}, B: {}}
network:
  nodes:
    a: {}
    x: {requires: {min_up: [{physical: [A, B], limit: $feeds}]}}
    b: {}
  links:
    ax: {ends: [a, x], capacity: 20}
    xb: {ends: [x, b], capacity: 20}
rules:
  - {nodes: '**', set: {detection_time: 0, fib_update_time: 0}}
domains: {net: {nodes: '**', spf_delay: 0, forwarding: {routing: shortest_paths, admission: none}}}
health:
  router: {nodes: x, require: {min_up: 100%}}
  faults: {nodes: x, require: {min_up: 100%}, counts: [failures]}
failures:
  feed-a: {physical: A}
maintenance:
  feed-b: {select: {physical: B}, duration: 4, phases: [{effect: down}], windows: [{start: 4, end: 8}]}
demands:
  d: {source: a, destination: b, rate: 4, scale: {values: [2, 3], every: 5, period: 10}}
questions:
  q: {type: loss_over_time, demands: d, horizon: 10, maintenance: [feed-b],
      outages: [{failures: feed-a, start: 1, end: 6}]}
```

```python
from netlab_model import TimeCaseResolver, ask, read_model

model = read_model("power.yaml")
time = ask(model, "q").time
assert time is not None
resolver = TimeCaseResolver(model)
work = (time.maintenance[0].tasks[0], 0)
for start, failures, tasks in ((1, time.outages, ()), (4, time.outages, (work,)), (6, (), (work,))):
    state = resolver.resolve(failures, tasks=tasks).failures
    broken = [
        group.identity[0] for group, bounds in zip(time.groups, resolver.broken(failures, tasks)) if bounds
    ]
    print(start, model.nodes.address(state.nodes), model.links.address(state.links), broken)
```

```text
1 [] [] []
4 ['x'] ['ax', 'xb'] ['router']
6 [] [] []
```

`x` is down on [4, 6), when both feeds are out, and the repair of A brings it back. The demand is 8 until 5 and 12 after,
so 8 + 12 = 20 Gb are lost. A policy or a limit first keeps the causes its `counts` names and then counts the feeds:
`faults` sees the failure of A alone, and for it the router is healthy.

Work on several feeds acts together: while both are drained, so is the node. A failure does not widen a drain. If A has
failed, a phase `drain: soft` on B moves no traffic off `x`, and `x` goes down when B does. A [gate](#maintenance-in-time)
that names a health policy of `x` holds the work on B back.

### Propagation delay

The model accounts for one-way propagation. It does not add queuing, serialization or node processing time.
A known fixed contribution may be included in a measured `delay`. Delay does not change routing, which reads
`metric`.

**From a physical element.** A stated `delay` measures the whole element. It contributes that amount and covers
its length, if known. Otherwise a chain unfolds its segments in order. A non-chain with a stated length
contributes that length. One that uses its holder's length takes the holder's pieces. A piece with neither
length nor delay leaves a gap.

An unmeasured length contributes length × `delay_per_length`. A chain's total length closes its gaps by
subtracting the lengths of its other pieces, measured pieces included. This requires all those lengths to be
known and every gap to have the same coefficient. A chain without a total leaves its gaps open for an outer
chain. The medium belongs to the pieces, not the chain. A held element using its holder's pieces can state its
own coefficient to retime known lengths and gaps. Use that coefficient for the inherited gaps before checking
that they share one. The holder itself still needs its gaps to have a known, common coefficient. The remainder
length must be known, and a measured piece can be kept only if the coefficient agrees with that of the measurement.

With km and ms, a coefficient of 0.005 means 5 µs per km. With m and s, the same coefficient is 0.000000005.
Choose the medium by rules over nonoverlapping selections. A rule for glass might match `attrs.medium: glass`
and set `delay_per_length: 0.005`. Two rules that assign different coefficients to the same piece are refused
with `stated-twice`.

| Physical element or chain | Delay in ms, or what must be written |
| --- | --- |
| `NY-CLE`, 800 km of glass | 4 |
| `CLE-CHI`, 500 km measured at 3.1 ms | 3.1, not 2.5 |
| `north`, the chain of those two | 7.1, not 6.5 |
| `route`, 1,500 km with `west` measured at 7 ms over 800 km and a glass gap | 10.5. If the measurement is 8 ms, 11.5. |
| The 1,500 km route with two glass gaps | 10.5. Together they occupy 700 km. |
| The route if `west` has no length | `missing-fact` at `west`. Write its length so the gap can be closed. |
| The route with gaps of two media | `missing-fact` naming both gaps. Write the length of a gap. |
| The route with a gap of unknown medium | `missing-fact` naming that gap. Write its coefficient or delay. |
| A gap without a containing total | `missing-fact` naming the gap. Write its length or delay, or the length of a containing chain. |
| A known length without a coefficient | `missing-fact` naming the piece. Write its coefficient or delay. |
| A held glass pair in a 1,400 km glass cable | 7. If the cable is measured at 7.3 ms, 7.3. |
| A held pair of coefficient 0.0034 in that cable | 4.76 if unmeasured. If measured under the glass coefficient, `missing-rule` naming the measured cable. State the pair's delay. |
| That same pair held by a chain of 800 km and 600 km of unmeasured glass | 4.76. If one segment was measured, `missing-rule` names that segment. |
| Fibre at 0.0034 ms/km held by a 1,000 km duct with an unmeasured 400 km piece and gaps | 3.4 even if the gaps have no medium or different media. The duct itself is refused. |
| `north` states 3 ms, but `CLE-CHI` states 3.1 ms | `rule-refused` at model build, naming `north` and both amounts. |

**One layout, two forms.** The 1,500 km layout below has 800 km measured at 7 ms, a glass gap and a glass tail
of 100 km. In either form, the glass contributes 700 × 0.005 ms. The result is 10.5 ms.

| Layout | Delay in ms, or what must be written |
| --- | --- |
| Flat, with `whole` made of `west`, `gap`, `tail` | 10.5 |
| Folded, with `sub` made of `west`, `gap`, and `whole` made of `sub`, `tail` | 10.5 |
| Folded, `gap` without a coefficient | `missing-fact` naming `gap`. The coefficient on either chain does not supply it. |
| Folded, `whole` states only 850 km | `rule-refused` naming `whole`. Its known pieces already occupy 900 km. |
| Folded, with 1,400 km stated on `sub` instead of 1,500 km on `whole` | 10.5 |
| Folded, with `sub` measured at 9.5 ms | 10, even if `sub` has no length. There is no gap to close. |

**From a link.** A link's own measurement takes precedence. A number supplies both directions. A map must
name both sending ends (`presence` for omission, `not-its-end` for a key that is not an end). Without a
measurement, a link uses the shared delay of all carriers with positive counts, or its holder's delay if
it has no such carriers. If carriers have known unequal delays, the link cannot be timed even when it
states its own `delay`. Write each circuit as a held link.

| Link | Delay in ms, or what must be written |
| --- | --- |
| `{via: north}` | 7.1 from each end |
| `{via: north, delay: {ny: 7.3, chi: 7}}` | 7.3 from `ny`, 7 from `chi` |
| Two or more circuits over glass pairs, each at 7 ms | 7 |
| Circuits over glass and hollow-core pairs, or over `north` and a 12.5 ms `south` | `missing-rule`, naming the carriers. A stated link delay does not lift it. |
| No measurement and no carrier or holder with a value | `missing-fact` naming the link and sending end. State the link's delay or supply the carrier's missing fact. |

A model can leave delays unknown. A complete delay reading needs both directions of every forwarding link,
even on links the traffic does not use. An author may, for example, set `delay: 0` on links inside a site
if that is the intended assumption. See [solver requests](results.md#for-solver-front-ends).

```yaml
# fibre-delay.yaml
units: {length: km, time: ms}
physical:
  X: {}
  Y: {}
  Z: {}
  W: {}
  west: {ends: [X, Y], length: 800, delay: 7}
  gap: {ends: [Y, Z], attrs.medium: glass}
  tail: {ends: [Z, W], length: 100, attrs.medium: glass}
  sub: {ends: [X, Z], segments: [west, gap]}
  whole: {ends: [X, W], segments: [sub, tail], length: 1500}
rules:
  - {physical: '**', match: {attrs.medium: glass}, set: {delay_per_length: 0.005}}
network:
  nodes:
    x: {location: X}
    w: {location: W}
  links:
    line: {ends: [x, w], capacity: 100, via: whole}
```

```python
from netlab_model import read_model, resolved_network

network = resolved_network(read_model("fibre-delay.yaml"))
delay = network.require_delay()
print(delay.from_a.value_at(0), delay.from_b.value_at(0), network.units.time)
```

```text
21/2 21/2 ms
```

## 7. Rules

A rule sets facts on the elements a selection names. Rules sit in the top-level list `rules`.

| Field | Value | Notes |
| --- | --- | --- |
| `nodes`, `links`, `physical`, `domains`, `demands`, `failures`, `maintenance`, `campaigns`, `questions`, `components`, `results` | the selection, by its section key (one of them) | rules cannot select `blueprints`, `rules` or `health` |
| `match` | condition | part 3 |
| `set` | a map of fields to values | facts only: a defining or derived field is refused (`not-settable`) |
| `expand` | `{vars, mode}` | the rule runs once for each row, its variables bound |

**A rule only sets facts.** It makes nothing and overrides nothing. A fact stated twice, by records or rules, must
agree, else the model is refused naming both (`stated-twice`). A dotted field is set leaf by leaf; a domain's members
and the `exclude` of a demand, demand set or `max_flow` question are united (parts 9 and 11).

**No order.** A rule whose selection reads a field another rule sets is applied after it; the order rules are written
in is never read. A cycle is refused, naming its rules and fields (`cycle`), and so is a rule that selects by a field
it sets.

**Variables.** A variable the selection binds (in its address, `'dev[$k]'`, or a counting form) may be read in `set`.
If the same name is visible in `vars`, the pattern is refused with `binding-conflict`. A whole selection value such
as `nodes: $pool` reads `vars` without binding a variable. A selection names elements, never records: a rule that meets some of a record's links sets the field on those links
only.

```yaml
# rules.yaml
network:
  nodes:
    leaf: {count: 2}
    spine: {count: 2, attrs.tier: core}
  links:
    up: {ends: [leaf, spine], capacity: 100}
rules:
  - {links: up, match: {ends: ['leaf[1]', '**']}, set: {metric: 10}}
  - {nodes: '**', match: {attrs.tier: core}, set: {attrs.drain: false}}
```

```python
from netlab_model import read_model

model = read_model("rules.yaml")
links = model.links
rows = range(len(links))
print([links.identity(row) for row in rows])
print(links.column("metric").decode(rows))
print(links.effective("metric").value.decode(rows))
print(model.nodes.column("attrs.drain").decode(range(len(model.nodes))))
```

```text
['up (leaf[1], spine[1])', 'up (leaf[1], spine[2])', 'up (leaf[2], spine[1])', 'up (leaf[2], spine[2])']
[10, 10, Absent(), Absent()]
[10, 10, 1, 1]
[Absent(), Absent(), False, False]
```

## 8. Domains and routing

A domain is a named set of nodes, links and physical elements, with facts about the set. Domains serve as failure
domains (a duct, a power feed), as routing domains, and as plain groups. Domains of different kinds overlap freely.

**Domain fields** (`domains`; holds `domains`):

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `nodes`, `links`, `physical` | selection | none | the members; naming a holder contains what it holds; several statements are united |
| `domains` | a map of held domains, or a selection of domains | none | held domains are addressed through it (`substation/feed[1]`); a domain contains the members of the domains it holds or names |
| `failure` | `{}` | none | makes it a failure domain: its failure fails its members |
| `forwarding` | a forwarding (below) | none | how the domain routes and admits the demands no mesh takes |
| `meshes` | a map of names to meshes (below) | none | LSP meshes, each for the demands it selects |
| `drain` | `{soft: {metric: <whole number>, as_path_prepend: <whole number>} or last_resort, hard: exclude}` | none | how a drain of the domain's elements is carried out (below) |
| `max_unavailable` | `{nodes, links, domains, counts}` | no limit | how much of the domain may be out at once ([limits](#limits-on-unavailable-elements)) |
| `transit` | flag | `false` | whether the routing domain carries traffic between other domains (below) |
| `linkflap_initial_backoff`, `linkflap_max_backoff` | time | 60 s, 300 s | Open/R penalty from port loss before readmission, doubled on each flap up to the maximum |
| `link_down_delay`, `link_up_delay`, `adjacency_delay` | time | 1 ms, 100 ms, 1 s | Open/R interface notification on loss and return, then waiting to publish new neighbours or metric changes |
| `hello_time`, `fastinit_hello_time` | positive time | 20 s, 500 ms | Open/R discovery intervals in normal and fast mode |
| `debounce_max` | time | 250 ms | upper limit for doubling the Open/R decision delay, at least `spf_delay` |
| `hold_time`, `route_delete_delay` | positive time, nonnegative time | 30 s, 1 s | Open/R neighbour expiry and delayed removal of a route without a replacement |
| `spf_delay`, `decision_delay` | time | refused where an answer depends on it | how long the routing takes to compute ([time facts](#time-facts)) |
| `controller_period`, `controller_delay` | time | 30 s; refused where an answer depends on it | how often the controller of the meshes reads the network, and how long it takes to program the tunnels ([tunnels in time](#tunnels-in-time)) |

Derived relations: `contains_nodes`, `contains_links`, `contains_physical`, `contains_domains` (computed, never
declared), `routers`. A cycle of domains that hold or name one another is refused.

**Routing domains.** A domain that writes `forwarding`, `meshes`, `drain` or `transit` is a routing domain. Its routers stand on
the devices it names and at the ends of its links. One routing domain wholly inside another is refused
(`routing-domain-inside`). Each link that a table may send on has a routing domain at each end, its pair (`pair_a`,
`pair_b`): a link named under exactly one routing domain's `links` is that domain's at both ends; any other end takes
the one routing domain that names its device. `pair_reason` says how the pair was found or why there is none.

**Which routing carries a demand.** A demand is carried by the routing domain that holds all its sources: by the mesh
of that domain that selects it, or else by the domain's `forwarding`. Either one computes its paths over the whole
network, other domains' devices and links included. A placement that asks a demand is refused (`no-forwarding`)
when the demand's sources lie in no routing domain or in two, or when no mesh selects it and its domain writes no
`forwarding`; a model may hold demands that only other questions read. A mesh takes, of the demands it selects,
those whose sources its domain holds, so two routing domains may each write `{match: {priority: 0}}`. A demand that
two meshes of its domain take is refused, naming both (`two-meshes`).

**Transit.** A router can forward a flow when any routing domain holding the router permits transit or contains
one of the flow's own ends. A router in no routing domain can carry any flow. This applies to every expanded flow
and to independent maximum-flow pairs. For a demand from s to t1 and t2, a non-transit domain holding t1 and x
allows the flow to t1 through x, but does not allow the flow to t2 through x. A pinned route or support that
traverses a barred router is refused at that operand, naming the route and domain (`rule-refused`).

**Per-demand restrictions.** [A demand's `exclude`](#keeping-traffic-off-named-paths) narrows the network
left by transit, failures and drains. Shortest paths and TE choose among the remaining paths. With
destination-based forwarding, this assumes the restricted class is steered into its own forwarding
context, such as a separate topology or VRF. The model describes the resulting paths, not the steering.
A computed `wcmp_controller` cannot carry a restricted demand (`not-implemented`).

A computed question checks every written hop of a carrying pinned route or support, including hops it
gets from another route, before applying a case's failures. A hop through an excluded element is refused
at the operand, even if the case already takes that hop down. With `forwarding: {from: q}`, the check
applies to the forwarding from `q`. When `q` provides a recorded table, only the table's rows are checked.

```yaml
# transit.yaml
network:
  nodes: {a: {}, x: {}, b: {}}
  links:
    ax: {ends: [a, x], capacity: 10, metric: 1}
    xb: {ends: [x, b], capacity: 10, metric: 1}
    ab: {ends: [a, b], capacity: 4, metric: 10}
domains:
  left: {nodes: a, forwarding: {routing: shortest_paths}}
  right: {nodes: b, forwarding: {routing: shortest_paths}}
  middle: {nodes: x, transit: false}
demands:
  d: {source: a, destination: b, rate: 10}
questions:
  fit: {type: placement, demands: d}
```

```python
from netlab_model import ask, read_model

model = read_model("transit.yaml")
request = ask(model, "fit")
for domain in request.network.routing_domains:
    print(model.nodes.address(domain.nodes), domain.transit)
```

```text
['a'] False
['x'] False
['b'] False
```

`d` runs from `left` to `right`, and `middle` holds neither end, so with `transit: false` the shortest path `a-x-b`
is closed to it. It takes `ab`, which admits 4 of its 10; 6 are `lost_capacity`. Written `transit: true`, `middle` carries all 10 on `a-x-b`. A demand from
`a` to `x` may use `middle` either way: `middle` holds its destination.

**A forwarding** names its routing and its fields in one map: `{routing: shortest_paths, allocation: weighted}`.

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `routing` | `shortest_paths`, `open_r`, `bgp`, `centralized_te`, `pinned` or `wcmp_controller` | refused | shortest paths by metric; BGP between autonomous systems (below); a controller that places the traffic on any paths; routes the model writes; a controller that sets the weights of shortest-path groups |
| `admission` | `controlled` or `none` | `controlled` | `controlled` admits the largest amount whose split fits on every link (admission control, RFC 2753); `none` sends the whole offer and drops what a link cannot take |
| `allocation` | `equal`, `weighted` or `optimized` | `equal` | `shortest_paths`, `pinned`: how a router splits over its next hops; `weighted` follows the vector `edge_weights` names (**Weight vectors** below), or the capacities where it names none; `optimized` under `shortest_paths` only |
| `source_allocation` | `equal` or `optimized` | `shortest_paths`: `optimized` with `allocation: optimized`, otherwise `equal`; `centralized_te`: `optimized` | `shortest_paths`, `centralized_te`: how the sources of one flow share its rate; `optimized` lets the controller choose, one synthetic head only for a counted optimized mesh. Uncounted TE optimizes over the physical sources. With equal or weighted next-hop splits the sources must split equally. Optimized next-hop routing also permits an explicit equal source split. `weighted` is refused (`not-implemented`) because the model has no field for source weights. |
| `edge_weights` | the name of a vector under `weights` | none | with `allocation: weighted` |
| `tie_break` | `fewer_hops`, `higher_capacity`, `higher_available_capacity` or `higher_headroom` | `fewer_hops` | `shortest_paths`: among paths of equal metric |
| `multipath`, `parallel_edges` | flag | `true` | `shortest_paths`: every equal path, or one; parallel links as several next hops, or one. `bgp` reads `multipath` alone: every equal BGP path, or one; equal IGP paths to its next hop all stay in use |
| `igp` | `shortest_paths` or `open_r` | none: no IGP | `bgp`: the routing inside each AS |
| `scope`, `igp_domain`, `bgp_edge` | `next_hop`, `group` or `all_routers`; `{nodes: <selection>}` each | `next_hop`; refused | `wcmp_controller`: two disjoint, nonempty sets of devices |
| `traffic_matrix` | `forecast` or `measured` | the constant demand; required for drawn demand and changing demand in time questions | `centralized_te`: the demand the paths are computed for ([uncertain demand](#uncertain-demand)) |
| `headroom` | number of 1 or more | 1 | with `traffic_matrix: forecast`: how many times the forecast the paths are computed for |
| `routes`, `supports`, `weights`, `forwarding_groups` | maps of named definitions | none; `routes` refused for `pinned` | below; `pinned` sends over every route of `routes` |

A field is read under the routing its row names; written under another routing it is refused, naming the field and
the routing (`unknown-key`). A `routes`, `supports`, `weights` or `forwarding_groups` entry that nothing in the
forwarding names is refused the same way, naming the entry.

A route gives one of `nodes`, `links` or the name of a `support`, and writes no direction: it starts at its first
node, or is walked from the end its first two links do not share; `head` is written only where the walk leaves it
open. A support lists the directed edges of an acyclic graph and can branch. A weight vector lists
`{router, link, value}` entries, as **Weight vectors** below describes. A forwarding group gives its `router` and its groups, each with a share and either
a link or children. The router is the sending node: a group's leaf and a weight entry name one of its links as part 4
names a link, and a `from` that names another node is refused (`not-its-end`). An edge of a support is one direction
of a link, `{link: <name>, from: <node>}`. Add `to` if the link record and sending node still match several wires
(part 4). The module resolves addresses and NetGraph checks the forwarding on that topology.

**Weight vectors.** With `allocation: weighted` and `edge_weights`, a router splits over its next hops by the
entries it has in the vector. A router with no entry splits equally. A router with entries needs one for every next
hop, and `value: 0` sends nothing over the link. A missing entry refuses the question (`rule-refused`) and names the
router, the link and the case. The weights affect only the split at the router where they are written.
With `admission: none`, traffic sent to a router whose next hops all have weight 0 is lost there.
With `admission: controlled`, the solver admits only an amount whose split delivers every unit.

With `entries: [{router: S, link: sa, value: 3}, {router: S, link: sb, value: 1}]`, S sends three parts over `sa` and
one over `sb`, and every other router splits equally. Without the second entry, a question in which S uses `sb` is
refused.

A next hop is a link over which a router sends traffic of the question to its destination. A link that is never one
needs no entry, such as the link back to the source, and neither does a router that no traffic reaches. Failures,
maintenance and drains change the next hops, so every case of the question is checked before any is solved, and the
first case with a missing entry is named. Parallel links are separate next hops. If `multipath: false` or
`parallel_edges: false` picks one link with a `tie_break` other than `fewer_hops`, every link of equal metric that it
picks from needs an entry.

For `pinned`, the next hops are the links of the `support` on a way from the route's `head` to the destination,
whatever fails, so `ask` refuses a missing entry itself. A route written with `nodes` or `links` has one next hop at
each router, which needs no entry. For `shortest_paths` the solver checks the entries, because it finds the routes.

**Open/R.** For converged routing, write `forwarding: {routing: open_r, admission: none}`.
Use a solver with Open/R support. A static question uses all equal shortest paths, including
parallel links. Each link costs the larger of the two ends' metrics in both directions. Add
a soft drain's increments on the affected end before taking the maximum. If the ends cost
1 and 9, increasing the first by 5 leaves the link at 9. Increasing it by another 5 raises
the link to 11. There is no separate increment on the destination's address. Static routing
uses one domain covering every router and needs no protocol timers. Ask about mesh demands
in a separate static question. The mesh controller uses the same Open/R costs and two-way
adjacencies even when every selected demand uses a mesh.

An Open/R adjacency needs both directions. With zero capacity in either direction,
the link is absent from static routes even in the initial state.
A `down` failure in either direction removes
the link from routes computed for the failed state. A directional `drop` loses data in
that direction and leaves routes unchanged. When using a table installed before the
failure, only the failed direction loses traffic.

For a `loss_over_time` question, write
`forwarding: {routing: open_r, admission: none}` without AS numbers, or
`forwarding: {routing: bgp, igp: open_r, admission: none}` with BGP. Use one routing domain
covering every router. Set `spf_delay` on it and a positive `delay` in both directions on every link.
The solver exchanges link state, takes the larger of the two advertised metrics and uses all equal
first hops. A soft drain raises the advertised metric on the selected side. Use a numeric
`drain.soft.metric` and also `as_path_prepend` under BGP. Static questions cannot compute BGP, including BGP over Open/R.

**BGP.** Use `routing: bgp` for routing between autonomous systems (RFC 4271). Model derives the sessions.
Route selection, announcements, drains and FIB installation require a BGP-capable NetLab-Sim.
Write `asn` on every node, by record, rule or `expand` column, and `decision_delay` on the domain. The sessions
follow from the numbers and the links:

- A link between two AS numbers carries one eBGP session, between its two ports.
- A link inside an AS belongs to the IGP. Write `forwarding.igp: shortest_paths` or `forwarding.igp: open_r` and set `spf_delay` on the domain.
  Without `forwarding.igp`, a link between two nodes of one AS is refused.
- Nodes of one AS that such links connect form a full mesh of iBGP sessions, one between each two loopbacks. Parts of
  an AS that no IGP link connects are separate meshes, with no session between them.

Every node announces its own address. A failure closes a session; it does not change which sessions the network has.

```yaml
# bgp.yaml
units: {rate: Gb/s, time: ms, resolution: 1}
network:
  nodes: {R: {asn: 65000}, E1: {asn: 65000}, E2: {asn: 65000}, X: {asn: 65100}}
  links:
    R-E1: {ends: [R, E1], metric: 10}
    R-E2: {ends: [R, E2], metric: 20}
    E1-X: {ends: [E1, X]}
    E2-X: {ends: [E2, X]}
rules:
  - {nodes: '**', set: {detection_time: 20, fib_update_time: 50, local_repair: true}}
  - {links: '**', set: {capacity: 100, delay: 1}}
domains:
  wan:
    nodes: '**'
    forwarding: {routing: bgp, igp: shortest_paths, admission: none}
    spf_delay: 10
    decision_delay: 10
    drain: {soft: {metric: 1000, as_path_prepend: 1}}
demands: {out: {source: R, destination: X, rate: 80}}
failures: {exit: {links: E1-X, effect: down}}
questions: {loss: {type: loss_over_time, demands: out, failures: exit, horizon: 1000}}
```

```python
from netlab_model import ask, read_model

model = read_model("bgp.yaml")
bgp = ask(model, "loss").bgp
names = model.nodes.addresses
for a, b, link in zip(bgp.sessions.a, bgp.sessions.b, bgp.sessions.link):
    print(names[a], names[b], "iBGP" if link < 0 else f"eBGP on {model.links.addresses[link]}")
print("IGP on", *(model.links.addresses[link] for link in bgp.igp_links))
```

```text
E1 X eBGP on E1-X
E2 X eBGP on E2-X
E1 E2 iBGP
E1 R iBGP
E2 R iBGP
IGP on R-E1 R-E2
```

Only a `loss_over_time` question computes BGP. A static question that would compute it is refused (`not-implemented`). A
recorded table under `domain: wan` and a `max_flow` question need no BGP computation. Use one routing domain
covering every leaf node (`not-implemented`). A message crosses each link in the link's `delay`, so every link needs one
above zero in both directions.

These are defaults of this release, not properties of BGP. A real network can differ in each:

| Default | Where a real network differs |
| --- | --- |
| eBGP accepts and announces every route | without a written policy, RFC 8212 lets nothing through. Here any AS carries traffic between its neighbours |
| no minimum interval between announcements (MRAI 0) | a nonzero interval slows the second and later changes |
| a full iBGP mesh over one IGP, one address on each node | route reflectors, or planes with an IGP each |
| among equal paths, a router prefers paths without the reserved drain ASN. It then compares AS paths lexicographically, ordering the reserved ASN above all ordinary ASNs, and uses node order if the paths still tie. The router announces one path and retains multipath forwarding | routers compare BGP identifiers |
| a session comes up in the delay of its path once | an exchange of several messages |

**A mesh** is a set of LSPs (RFC 4972, a TE mesh group): for the demands it selects, it lays `count` LSPs between each
head and tail and places the traffic on them.

| Mesh field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `demands` | selection of demands | refused | the demands it carries, of those its domain carries; `{match: {priority: 0}}` takes demands with a written or inherited zero priority; a selected set expands to its demand leaves once. Apply a match to those leaves' effective facts, including inherited priorities. A child's explicit priority takes precedence over its parent's |
| `count` | whole number from 1 to 10000, or `{up_to: <whole number from 1 to 10000>}` | refused | the LSPs between each head and tail: exactly that many, or at most that many |
| `routing` | `centralized_te` or `distributed_te` | refused | a controller places the LSPs; or each head computes its own (constrained shortest paths) |
| `admission` | `controlled` or `none` | `controlled` | as for a forwarding |
| `source_allocation` | `equal` or `optimized` | `optimized` | `centralized_te`; as for a forwarding: `optimized` is one head for a flow's sources together, `equal` a head for each source |
| `prefer_headroom` | flag | `false` | `centralized_te`: among equal placements of the LSPs, the one that leaves more free capacity |
| `traffic_matrix`, `headroom` | as for a forwarding | as for a forwarding | `centralized_te` |
| `max_metric`, `max_stretch` | number | none | `distributed_te`: an LSP's metric at most this, or at most this times the shortest; one of them |
| `min_unreserved_bandwidth` | quantity, in the unit of rate | 0 | `distributed_te`: the minimum rounds up at `q`. A link with less free capacity is not used |
| `tie_break` | as for a forwarding | `fewer_hops` | `distributed_te` |
| `parallel_edges` | flag | `true` | `distributed_te` |

A head is a source leaf of a flow, and a tail a destination leaf; with `source_allocation: optimized` the sources of
one flow share one head, which the controller feeds. Demands of one head and tail in one mesh share its LSPs, and
each keeps its own claim in the sharing of their priority (part 9). A shared set uses only paths that meet the hard
restrictions of all its members and of the set. Demands that need different paths use separate sets.
In particular, each member's exclusion binds the shared LSPs, so none can use a path another excludes.
A mesh's demands share one priority; a mesh whose
demands have two is refused, naming two of them. Answers name a mesh `<domain>/<mesh>` and give its loads and losses.

**Priority order.** Demands are placed in priority order, lower first, each priority on what the earlier ones left,
whatever mesh or forwarding carries them. Non-reserving sets choose paths independently on service available at the
start of the priority. Controlled reserving sets choose paths once, in model address order. Each slot first tries
its full nominal share on the reservable bandwidth left by earlier plans. If that does not fit, it may plan a
smaller width using only the preceding slots of its own set. A planned width does not become a hold. Up slots
share actual traffic in whole units, with equal weights, and each holds exactly what it carries. In signal order
each link must have enough reservable bandwidth for the hold and for the slot's minimum unreserved bandwidth.
With `admission: none`, each slot signals for its full nominal share. A down slot holds and carries nothing.
Per-class bandwidth pools (DS-TE, RFC 4124) are not in the language.

Three meshes and the forwarding of the rest, over a direct link and a two-hop path:

```yaml
# meshes.yaml
network:
  nodes: {DC1: {}, M: {}, DC2: {}}
  links:
    direct: {ends: [DC1, DC2], capacity: 400, metric: 10}
    up: {ends: [DC1, M], capacity: 400, metric: 10}
    down: {ends: [M, DC2], capacity: 400, metric: 10}
demands:
  web: {source: DC1, destination: DC2, rate: 300, priority: 0}
  search: {source: DC1, destination: DC2, rate: 200, priority: 1}
  backup: {source: DC1, destination: DC2, rate: 500, priority: 2, attrs: {class: bulk}}
  logs: {source: DC1, destination: DC2, rate: 100, priority: 3}
domains:
  backbone:
    nodes: '**'
    forwarding: {routing: shortest_paths}
    meshes:
      gold: {demands: {match: {priority: 0}}, count: 16, routing: centralized_te}
      silver: {demands: {match: {priority: 1}}, count: 16, routing: centralized_te}
      bronze: {demands: {match: {attrs.class: bulk}}, count: {up_to: 8}, routing: centralized_te}
questions:
  fit: {type: placement, demands: '**'}
```

```python
from netlab_model import ask, read_model

model = read_model("meshes.yaml")
request = ask(model, "fit")
for i, scope in enumerate(request.demands.forwarding):
    policy = request.forwarding_models[scope]
    print(model.demands.addresses[request.demands.rows[i]], policy.mesh, request.demands.rate.value_at(i))
```

```text
web gold 300
search silver 200
backup bronze 500
logs None 100
```

The two paths together carry 800. The first two priorities reserve room for 300 and 200, leaving 300 for
`backup`. The unmeshed `logs` comes last and finds both paths full. The module supplies the request shown above.
The engine computes delivery and the directional loads.

**Drain.** A drain (part 10) says what an element should do; the domain's `drain` says how its routing does it. A
node follows the routing domains that hold it; one direction of a link follows the routing domain at its sending end,
and where several routing domains hold the sending node, the node's rule (below).

- `hard: exclude`: a hard-drained element is left out of routing. A hard-drained node carries no traffic at all,
  its own included: a demand from it or to it delivers nothing.
- `soft: {metric: M}`: add M to each drained direction. A router can drain by raising the metric on all its logical
  interfaces, including its loopback. Other routers reach that loopback as a BGP next hop. Raising its cost breaks
  the equal IGP cost to the next hops that lets iBGP split traffic across them. The model raises the node's outgoing
  directions and, under `shortest_paths`, assigns its own address a prefix metric of M.
  Open/R uses the maximum rule above for both directions and accepts only numeric soft drains.
  A route through the node pays M on departure. With shortest paths, the node's first hops all rise equally, so its
  outgoing choices do not change. M is written, as practice differs. Under `shortest_paths`, a network that drains by
  AS-path prepend or MED can be approximated by this rise in metric. Under `bgp`, write `as_path_prepend`.
- `soft: last_resort`: prefer a route that avoids all marked directions. A drained node marks both its outgoing
  directions and its own address. Among routes to one destination, in hop-by-hop routing each router prefers a
  clear continuation from its own position. In TE, each crossing of a marked direction counts once after admission,
  so a path over two marked directions ranks behind one over a single mark when no clear path fits. An ordinary
  metric breaks ties between paths with the same mark count.

- `soft: {as_path_prepend: N}`, under `bgp` only: make the paths through the element look N numbers longer, 1 to 255. A
  drained node repeats its own AS number N more times to its neighbours in other ASes. To its neighbours in its own AS
  it sends N copies of a number set aside for the drain, because they reject a path that holds their own. The model
  picks that number: the largest private 32-bit AS number that no node has. The node's own choice of routes does not
  change, so it keeps sending traffic out while the others move away. On a link between two ASes, a drain from A to B
  makes B prepend in its announcements toward A. For a drain in both directions, both ends prepend. Node and link
  prepends add up. With `forwarding.igp`, write `metric` too: `soft: {metric: M, as_path_prepend: N}`. M rises on the links
  inside the AS, and a drained link inside it changes only its metric. `hard` and `last_resort` are refused under `bgp`
  (`no-drain-policy`), so a [health policy](#health-policies) there can drain only with `soft: {metric: M}`.
  N can be too small. If the other way out is longer by two numbers, N of 1 moves nothing. The model does not refuse
  this, since the traffic must stay when there is no other way out. The answer shows it as loss when the element
  goes down.

A computed question using a TE mesh is refused if any of its states requires a BGP prepend, even alongside a
metric increase. An internal link drain changes only the metric and is allowed.

A node's outgoing-direction actions apply in hop-by-hop routing and TE. `pinned` routes are written, so a soft drain
does not change them; a hard drain still removes the element.

| Routing | Prefix metric | Last-resort address |
| --- | --- | --- |
| Hop-by-hop (`shortest_paths`, `wcmp_controller`) | Add M to the cost of reaching the address | Use a marked address only when no clear member of the pool is reachable |
| `open_r` alone or as an IGP | No extra cost at an address. The last link already includes the receiving end's metric | Refused |
| `bgp` with `igp: shortest_paths` | Add M to the cost of reaching the address inside the AS | Refused |
| TE (`centralized_te`, including meshes, and `distributed_te` meshes) | Not used. TE computes paths over the link metrics and adds no cost at an address | Use a marked tail only when no clear tail fits |
| `pinned` | Not used. The routes are written | Not used. The routes are written |

The address mark ranks before marked directions: a clear member (in TE, a clear tail) is used whenever it is
reachable (in TE, fits), even over marked directions.

With hop-by-hop routing, if two equal-cost exits each carry 5 of a pooled demand, raising the cost of one sends
all 10 to the other. A demand to the drained exit alone can still reach it.

An element that several tasks drain in one case is drained once, hard where any of them is hard (part 10). Each
element drained with `soft: {metric: M}` raises its directions once. If node `X` and link `X-Y` are both drained
with M of 10, a metric of 3 becomes 23 from `X` to `Y` and 13 from `Y` to `X`. In hop-by-hop routing, reaching `X`
costs 10 more at its address, in addition to the cost of the path. A drain whose element has no policy for it is
refused, naming the element and the domain, or that no routing domain holds it (`no-drain-policy`). The same refusal
applies to a node held by routing domains with different policies for that drain. Forwarding is computed with the
drains of its case in force.
The resulting directed metric must be in `1 <= metric < 2**62` and a prefix metric in `0 <= metric < 2**62`.
An overflowing direction is refused (`engine-refused`), naming the direction and all contributing drains.
An overflowing prefix metric is refused with the same rule, naming the node. Both diagnostics begin with `metrics:`.

A shared duct as a failure domain, and two routing domains:

```yaml
# domains.yaml
network:
  nodes:
    dc1: {nodes: {r: {count: 2}}}
    dc2: {nodes: {r: {count: 2}}}
  links:
    dc1-dc2:
      ends: [dc1, dc2]
      links:
        wan: {ends: ['dc1/r[$i]', 'dc2/r[$i]'], capacity: 100, attrs.duct: d7}
domains:
  duct-7: {links: {links: '**', match: {attrs.duct: d7}}, failure: {}}
  east: {nodes: dc1, forwarding: {routing: shortest_paths}}
  west: {nodes: dc2, forwarding: {routing: shortest_paths}}
failures:
  duct: {domains: duct-7}
```

```python
from netlab_model import read_model

model = read_model("domains.yaml")
domains, links, nodes = model.domains, model.links, model.nodes
for row, name in enumerate(domains.address(range(len(domains)))):
    contained = links.address(domains.relation("contains_links").targets_at(row))
    routers = nodes.address(domains.relation("routers").targets_at(row))
    print(name, contained, routers)
rows = range(len(links))
print(links.column("pair_a").decode(rows), links.column("pair_b").decode(rows))
```

```text
duct-7 ['dc1-dc2/wan', 'dc1-dc2/wan'] []
east [] ['dc1/r[1]', 'dc1/r[2]']
west [] ['dc2/r[1]', 'dc2/r[2]']
[Absent(), 'east', 'east'] [Absent(), 'west', 'west']
```

`duct-7` contains both wires, so the failure set `duct` cuts both at once. Each wire runs from `east` at one end to
`west` at the other. A demand from `dc1` is carried by `east`'s forwarding, all the way to `dc2`.

## 9. Demands

A demand is traffic from a set of leaves to another, at a rate. A set of demands holds demands and gives them a
priority, a scale and a restriction on their paths. The routing domain of its sources carries a demand (part 8).

**Demand fields** (`demands`; a record that holds `demands` is a set):

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `source`, `destination` | selection of nodes, with `group_by: <field>` allowed | refused | **defining**; leaves only; the selected leaves are the roster |
| `rate` | quantity, in the unit of rate | refused | **defining**; 0 is a demand asking nothing; each member of a counted or expanded demand carries the full rate |
| `mode` | `pairwise` or `combine` | refused where an end names several leaves | **defining**; how several leaves at an end share the rate |
| `group_mode` | `per_group` or `group_pairwise` | refused where both ends are grouped | **defining**; how two grouped ends pair their groups; refused unless both ends are grouped |
| `priority` | whole number | with no priority written in the placement, all its demands are one priority | **held**; lower is placed first; demands of one controlled priority share by turns (below); written for some of a placement's demands and not another, the placement is refused |
| `scale` | number of 0 or more, or `{mean, distribution, sigma}` | 1 | multiplies the rate along with each containing set’s scale; the map states an uncertain volume ([uncertain demand](#uncertain-demand)) |
| `exclude` | one capture target item or a list of them | nothing excluded | the paths of every leaf must avoid these nodes, links and sending directions |

Derived columns: `is_set`, `source_group_by`, `destination_group_by`. A set states only `demands`, `priority`, `scale`,
`exclude` and the fields every record takes. A `rate`, an end, or a `mode` on a set is refused.
`{demands: '**', match: {source: DC1}}` selects the demands from `DC1`.
An omitted priority with no inherited value stays absent for selection. The solver request and answer use 0
for the single implicit priority. A mesh selector for `priority: 0` matches only written or inherited zero.

**Several leaves at an end.** `pairwise` gives each source-destination pair an equal fixed share: one pair's cut costs
only its share. `combine` treats the sources as one pool and the destinations as one pool. `group_by` groups an end's
leaves by a field's value; a leaf of a grouped end without the field is refused (write a `match` to leave it out).
The one rate is divided equally among branches. With one end grouped, each of its groups is a branch to the whole
other end. With both ends grouped, `group_mode` pairs them: `per_group` makes a branch of each label both ends share,
`group_pairwise` one of each ordered pair of different labels. A demand from a leaf to itself is discarded whole
(`self_pair`), shown apart from what is delivered or lost.

Placement and recorded-table replay divide units in the same group and pair order. Group labels compare by typed
value, including the contents of a map. Numbers sort numerically, then text sorts by value, then other labels sort
by their canonical spelling. An ungrouped end is one group with no written label. If `per_group`
finds no shared label, the demand is refused, naming its ends and the field.
Pairs within each branch are ordered by model address (`x[2]` before `x[10]`). Whole units divide equally at each
split, with one extra unit for each of the first branches or pairs until the remainder runs out.
At `resolution: 1`, two groups labelled 2 and 10 receive 6 and 5 of an 11-unit rate.

**Traffic with no path is lost.** Only a demand whose own end is down is excused: under `pairwise`, a leaf of an end
that is down excuses its own pairs' share, and the rest is asked. A drained end or a dropped end (part 10) is not
down: its traffic is asked, and what does not arrive is lost.

### Uncertain demand

A forecast can be wrong. Write the spread of its error as a `scale`, and a placement or a time question with
`iterations` and `seed` draws the demand of each case or run, together with its failures if the question has any.

| Field of `scale` | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `mean` | number of 0 or more | refused | the mean of the factor; 1 keeps the forecast as the mean |
| `distribution` | `lognormal` | refused | never negative |
| `sigma` | positive number | refused | the standard deviation of the logarithm of the factor. Take it from past forecasts: the standard deviation of ln(actual / forecast) |

**One draw for each record that states the map.** All demands of a set with the map grow and shrink together. For an error
of each demand's own, write the map on the demands, for example with a rule on `matrix/*`. For one of each pair of
cities, give each pair a set. Maps on nested sets multiply. The seed, the number of the draw and the address of
the record choose the random numbers, so another demand or another failure does not change them. A demand with
several leaves at an end is drawn once and then divided. The language sets no limit on `sigma`, but a very large
one can give a factor that the 64-bit calculation rounds to 0. Such a draw is refused (`range`).

**The paths.** A controller may have laid its tunnels before the traffic changed. So a `centralized_te`
forwarding or mesh must say which demand they were laid for (`missing-rule`) if it carries drawn demand, or if drawn
demand of the same or an earlier priority can take capacity from what it carries. Traffic in a part of the network
that no link connects to the drawn demand needs no field. In a connected network the field is needed even if the
paths turn out to share no link, because the question is checked before any path is computed. The field takes one of two values:

- `traffic_matrix: forecast`: the paths and their shares are computed for the mean demand in each failure
  state, and the drawn demand is sent over them. `headroom: 1.8` computes them for 1.8 times the mean. Demand that
  did not fit then has no tunnel and is lost for lack of capacity. Demands are admitted in priority order.
- `traffic_matrix: measured`: the paths are computed for the drawn demand of each case.

`admission` still decides what happens to demand that does not fit on those paths. `shortest_paths` with equal or
written weights, `pinned`, `bgp` and `open_r` do not read the volume and need no field. `distributed_te`,
`wcmp_controller`, `allocation: optimized` and a `tie_break` by free capacity do, and are refused in the same
places (`not-implemented`). `headroom` above 1 needs one forwarding or one mesh to carry all the domain's demand in the question.

**The questions.** Case 0 is the healthy network with the mean demand. Each draw is one more case. A placement
that selects drawn demand requires `iterations`. `max_scale` searches the mean demand and says so in its answer; with `iterations`
it is refused. It reads the capacity of the network, so it computes paths for each demand it tries, whatever
`traffic_matrix` and `headroom` say.

With constant `mean` and `sigma`, `loss_over_time` draws the demand once per run: the network carries that offer from
zero to the horizon, through all failures, health reactions and maintenance. Run 0 is the control with the mean
demand, and each draw is a run of its own, with `Request.run_amounts(study, run)` for its opening offer. Draw 5 has the
same factor as draw 5 of a placement with the same seed. A `centralized_te` mesh needs `traffic_matrix: measured` with
drawn demand or a demand profile, because its controller lays paths for the traffic it reads during the run (`forecast`
is refused, `not-implemented`). A gate question draws its own demand, if it draws any: an operator who approves the work does
not know the actual traffic of the run, even if both questions write the same seed.

```yaml
# uncertain-demand.yaml
network:
  nodes: {A: {}, B: {}, C: {}}
  links:
    A-B: {ends: [A, B], capacity: 100}
    B-C: {ends: [B, C], capacity: 100}
    A-C: {ends: [A, C], capacity: 100}
domains:
  wan: {nodes: '**', forwarding: {routing: centralized_te, traffic_matrix: forecast, headroom: 1.8}}
demands:
  matrix:
    scale: {mean: 1, distribution: lognormal, sigma: 0.3}
    demands:
      A-B: {source: A, destination: B, rate: 80}
      A-C: {source: A, destination: C, rate: 40}
failures:
  mix:
    modes:
      - {weight: 9, failures: []}
      - {weight: 1, failures: [{links: '**', any: 1}]}
questions:
  risk: {type: placement, demands: matrix, failures: mix, iterations: 1000, seed: 11, max_loss_ratio: 0.01}
```

```python
from netlab_model import ask, read_model

request = ask(read_model("uncertain-demand.yaml"), "risk")
print(len(request.studies[0].cases.causes), request.demands.drawn_scales[0].address)
for case in range(3):
    print(case, [round(float(amount), 2) for amount in request.case_amounts(0, case)])
```

```text
1001 matrix
0 [80.0, 40.0]
1 [80.97, 40.49]
2 [76.96, 38.48]
```

### Demand profiles

Write a series instead of a numeric `scale`, `mean` or `sigma` to change it with time. Each series has a
nonempty list of `values` and a positive `every`. Each value holds for one step. With `period`, the series
repeats and the period must equal the number of values times `every`. Without it, the selected series must
cover the entire time question's interval or the instant of a static question. `start` defaults to 0
and can be negative. At time `t` the index is the floor of `(t - start) / every`, taken modulo the
length for a repeating series. Time fields use the model's time unit. Variables can supply whole series,
lists of values or individual fields.

```yaml
# demand-profile.yaml
units: {time: s}
vars:
  half_day_start: 36000
  office: {values: [1, 2], every: 43200, period: 86400}
network:
  nodes: {A: {}, B: {}}
  links:
    link: {ends: [A, B], capacity: 100}
domains:
  wan: {nodes: '**', forwarding: {routing: shortest_paths}}
demands:
  office: {source: A, destination: B, rate: 60, scale: $office}
  jitter:
    source: A
    destination: B
    rate: 60
    scale:
      mean: $office
      distribution: lognormal
      sigma: 0.15
      redraw: {every: 1800, correlation: 0.9}
questions:
  morning: {type: placement, demands: office, at: $half_day_start}
  evening: {type: placement, demands: office, at: 72000}
  sample: {type: placement, demands: jitter, at: 72000, iterations: 3, seed: 11}
```

```python
from netlab_model import ask, read_model

model = read_model("demand-profile.yaml")
for name in ("morning", "evening"):
    print(name, ask(model, name).case_amounts(0, 0)[0])
sample = ask(model, "sample")
print("draw", f"{float(sample.case_amounts(0, 1)[0]):.2f}")
```

```text
morning 60
evening 120
draw 123.29
```

Nested scales multiply, so an outer weekly series can reduce both values on weekends. For observed rates,
use `rate: 1` and write the rates as the series.

A drawn scale can add `redraw: {every: 1800, correlation: 0.9}`. Write both fields. The positive step is
measured from zero, separately from any series' clock. The correlation is between −1 and 1 inclusive.
The initial standard normal `z` evolves at each redraw as `ρz + sqrt(1−ρ²)ε`, with independent standard
normal innovations `ε`. The draw at time `t` multiplies the current mean by `exp(σ(t)z − σ(t)²/2)`.
Without `redraw`, the initial `z` holds throughout, including when a series changes the current `sigma`.
The process continues across the period boundary. Put a fixed forecast error and a changing deviation on
different nested sets to use both. The solver rounds the final offer once before splitting demand.

A static `placement` or `max_scale` that selects a series or a redraw requires `at`. The placement's
draw at that time matches the same draw of a time question with the same seed. `max_scale` searches using
the means at that time. A deterministic series can be used in a `max_scale` that samples failures.
For `forwarding: {from: q}`, the two questions must have equal effective offers at their respective times.
A gate question gets its time from the run. With `iterations` it uses its own
trajectories, and without `iterations` it uses the means. See [the demand timeline](results.md#demand-timelines)
for simulator and gate reads.


### Keeping traffic off named paths

Write `exclude: L` to keep one demand off link L while other demands can still use it. The restriction
belongs to the traffic, so it travels with the demand into placement and maximum-scale questions. It is
the union of the demand's own exclusion, every enclosing set's exclusion and all rules that set it on
any of them. A rule can add restrictions but cannot reopen a path. Selections in `exclude` resolve at
`ask` after all rules, so a filter sees tags set by another rule, regardless of the order of those rules.

An item uses the [capture target forms](#15-recorded-forwarding-tables). A bare address names a node or
link from the root. If both sections use the name, select the section explicitly. A node holder names its
leaves and a link holder names its forwarding wires. A sending direction leaves the reverse usable.
Excluding both directions is the same as excluding the whole wire. For example:

- `{links: '**', match: {attrs.leased: true}}` names the tagged links.
- `{links: L, from: A}` names L's direction from A. Add `to: C` to identify a specific wire.
- `{links: {links: '**', match: {attrs.leased: true}}, from: A}` filters first and names the sending
  directions. A flat `match` beside `from`, or a `to` without `from`, is refused.

The carrying domain does not change. The permitted paths also obey transit, failures and drains.
An excluded element cannot become a last resort. If there is no permitted path, computed placement reads
`lost_path`. That traffic is not excused. Excluding a source or destination leaf of the demand's flows,
including any pooled member, is refused at `ask` even at rate zero. A recorded table is checked on its
reachable rows rather than recomputed.

**Example 1 — A leased link.** User traffic can cross L. Replication must use the detour.

```yaml
# leased.yaml
network:
  nodes: {A: {}, B: {}, C: {}}
  links:
    L: {ends: [A, C], capacity: 10, attrs.leased: true}
    ab: {ends: [A, B], capacity: 10}
    bc: {ends: [B, C], capacity: 10}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands:
  user: {source: A, destination: C, rate: 6, priority: 0}
  bulk:
    priority: 1
    exclude: {links: '**', match: {attrs.leased: true}}
    demands:
      replication: {source: A, destination: C, rate: 8}
failures:
  cut-ab: {links: ab}
questions:
  fit: {type: placement, demands: '**', failures: [cut-ab]}
  most: {type: max_scale, demands: '**', resolution: 0.01}
  flow: {type: max_flow, source: A, destination: C, exclude: L, failures: [cut-ab]}
```

| Reading | With the exclusion | Without the exclusion |
| --- | --- | --- |
| `fit`, healthy | user 6, replication 8, loads L 6, ab 8, bc 8 | user 6, replication 4, `lost_capacity` 4, load L 10 |
| `fit`, ab down | user 6, replication 0, `lost_path` 8, load L 6 | user 6, replication 4, `lost_capacity` 4, load L 10 |
| `most` | 5/4 | 71/100, the largest multiple of 1/100 at most 5/7 |
| `flow`, healthy / ab down | 10 / 0 | 20 / 10 |

The native healthy capacity for `flow` is 10 with the exclusion. The least permitted metrics in the
healthy placement are 1 for user traffic and 2 for replication. Changing the replication exclusion to
`{links: L, from: A}` gives the same readings for A to C. A replication demand of 8 from C to A with
that direction excluded can still deliver 8 on L.

Inspect the request and compare the unrestricted placement, scale and capacity:

```python
from pathlib import Path

from netlab_model import ask, attach, build_model, read_document, read_model
from ngraph import Outputs
from ngraph.frontend import run

model = read_model("leased.yaml")
request = ask(model, "fit")
for name, targets in zip(model.demands.address(request.demands.rows), request.demands.exclude, strict=True):
    print(name, model.links.address(targets.links))
print("flow exclusion", model.links.address(ask(model, "flow").flows.exclude.links))

plain = read_document(Path("leased.yaml").read_bytes(), name="leased.yaml").data()
del plain["demands"]["bulk"]["exclude"]
del plain["questions"]["flow"]["exclude"]
model = build_model(plain)
request = ask(model, "fit")
study = attach(model, request, run(request, outputs=Outputs(loads=True))).studies[0]
for case in (0, 1):
    for quantity in ("delivered", "lost_capacity", "lost_path"):
        print(
            case,
            quantity,
            dict(zip(model.demands.address(request.demands.rows), study.value(quantity, case))),
        )
    print(
        "loads",
        {row.link: row.value for row in study.load_rows(case, request.network.link_rows) if row.value},
    )
for question, quantity, cases in (("most", "scale", (0,)), ("flow", "flow", (0, 1))):
    request = ask(model, question)
    study = attach(model, request, run(request)).studies[0]
    print(question, *(study.value(quantity, case) for case in cases))
```

```text
user []
bulk/replication ['L']
flow exclusion ['L']
0 delivered {'user': 6, 'bulk/replication': 4}
0 lost_capacity {'user': 0, 'bulk/replication': 4}
0 lost_path {'user': 0, 'bulk/replication': 0}
loads {'L': 10}
1 delivered {'user': 6, 'bulk/replication': 4}
1 lost_capacity {'user': 0, 'bulk/replication': 4}
1 lost_path {'user': 0, 'bulk/replication': 0}
loads {'L': 10}
most 71/100
flow [20] [10]
```

**Example 2 — Two planes meet at R.** To keep blue traffic in plane 1, exclude plane 2's links,
even though they are cheaper. Excluding the shared router itself would cut both planes. A new plane 2
link is kept out only if it carries the tag the filter reads.

```yaml
# planes.yaml
network:
  nodes: {S: {}, R: {}, T: {}}
  links:
    sr1: {ends: [S, R], capacity: 7, metric: 2, attrs.plane: 1}
    rt1: {ends: [R, T], capacity: 7, metric: 2, attrs.plane: 1}
    sr2: {ends: [S, R], capacity: 11, metric: 1, attrs.plane: 2}
    rt2: {ends: [R, T], capacity: 11, metric: 1, attrs.plane: 2}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands:
  blue: {source: S, destination: T, rate: 6, exclude: {links: '**', match: {attrs.plane: 2}}}
failures: {cut-sr1: {links: sr1}}
questions: {fit: {type: placement, demands: '**', failures: [cut-sr1]}}
```

| Blue traffic | Healthy | sr1 down |
| --- | --- | --- |
| Without exclusion | 6 on sr2 and rt2 | 6 on sr2 and rt2 |
| Exclude plane 2's links | 6 on sr1 and rt1 | 0 delivered, `lost_path` 6 |
| `exclude: R` | 0 delivered, `lost_path` 6 | 0 delivered, `lost_path` 6 |

```python
from pathlib import Path

from netlab_model import ask, attach, build_model, read_document, read_model
from ngraph import Outputs
from ngraph.frontend import run

model = read_model("planes.yaml")
request = ask(model, "fit")
print("blue excludes", sorted(model.links.address(request.demands.exclude[0].links)))
plain = read_document(Path("planes.yaml").read_bytes(), name="planes.yaml").data()
del plain["demands"]["blue"]["exclude"]
model = build_model(plain)
request = ask(model, "fit")
study = attach(model, request, run(request, outputs=Outputs(loads=True))).studies[0]
for case in (0, 1):
    print(
        sorted((row.link, row.value) for row in study.load_rows(case, request.network.link_rows) if row.value)
    )
```

```text
blue excludes ['rt2', 'sr2']
[('rt2', 6), ('sr2', 6)]
[('rt2', 6), ('sr2', 6)]
```

**Example 3 — One mesh or two.** In `leased.yaml`, give both demands priority 0 and use
`units: {resolution: 1}`. Put both demands in one centralized TE mesh with `count: 1`,
or put `user` and `bulk` in separate meshes with that same count and routing. A shared
LSP set can use only paths allowed by every demand that uses it.

| Layout | User delivered | Replication delivered | Loads |
| --- | --- | --- | --- |
| One mesh, no exclusion | 4 | 6 | L 10 |
| One mesh, bulk excludes L | 4 | 6 | ab 10, bc 10, L 0 |
| Two meshes, no exclusion | 4 | 6 | L 10 |
| Two meshes, bulk excludes L | 6 | 8 | L 6, ab 8, bc 8 |

The shared mesh's total grant is the same with or without the exclusion. Only the loads show the detour.
With `resolution: auto` NetGraph chooses `q = 1/1024` for this network. The shared grant of 10 splits
into 4389/1024 for the user and 5851/1024 for replication.

```python
from pathlib import Path

from netlab_model import ask, attach, build_model, read_document
from ngraph import Outputs
from ngraph.frontend import run

for selectors in ({"te": "**"}, {"te-user": "user", "te-bulk": "bulk"}):
    plain = read_document(Path("leased.yaml").read_bytes(), name="leased.yaml").data()
    plain["units"] = {"resolution": 1}
    plain["demands"]["bulk"]["priority"] = 0
    plain["domains"]["net"]["meshes"] = {
        mesh: {"demands": selection, "count": 1, "routing": "centralized_te"}
        for mesh, selection in selectors.items()
    }
    plain["questions"] = {"fit": {"type": "placement", "demands": "**"}}
    model = build_model(plain)
    request = ask(model, "fit")
    names = model.demands.address(request.demands.rows)
    excluded = {name: model.links.address(value.links) for name, value in zip(names, request.demands.exclude)}
    print(len(selectors), "mesh set(s), replication excludes", excluded["bulk/replication"])
    del plain["demands"]["bulk"]["exclude"]
    model = build_model(plain)
    request = ask(model, "fit")
    study = attach(model, request, run(request, outputs=Outputs(loads=True))).studies[0]
    delivered = dict(
        zip(model.demands.address(request.demands.rows), study.value("delivered", 0), strict=True)
    )
    print(
        "unrestricted",
        delivered["user"],
        delivered["bulk/replication"],
        {row.link: row.value for row in study.load_rows(0, request.network.link_rows) if row.value},
    )
```

```text
1 mesh set(s), replication excludes ['L']
unrestricted 4 6 {'L': 10}
2 mesh set(s), replication excludes ['L']
unrestricted 4 6 {'L': 10}
```

**Example 4 — One link, each answer kind.** Only L remains, and replication excludes it.
The computed placement and its replay lose all 8 to path. A recorded table either contradicts the
exclusion or drops by its own admission and forwarding rules.

| Answer | Offered | Admitted | Unadmitted | Delivered | Dropped | Lost path | Lost capacity |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Computed `snapshot` | 8 | – | – | 0 | – | 8 | 0 |
| Replay from `snapshot` | 8 | – | – | 0 | – | 8 | 0 |
| Recorded table sends over L | Refused at A's row, naming replication and L from A | | | | | | |
| Recorded drop at A, controlled | 8 | 0 | 8 | 0 | 0 | 0 | 0 |
| Recorded drop at A, `none` | 8 | – | – | 0 | 8 | 8 | 0 |

The computed rows above have the same loss under either admission mode. The Python example supplies the table's model digest before asking for replay.

```yaml
# excluded-link.yaml
units: {resolution: 1}
network:
  nodes: {A: {}, C: {}}
  links: {L: {ends: [A, C], capacity: 10}}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands:
  bulk:
    demands:
      replication: {source: A, destination: C, rate: 8, exclude: L}
questions:
  snapshot: {type: placement, demands: bulk}
  replay: {type: placement, demands: bulk, forwarding: {from: snapshot}}
  recorded: {type: placement, demands: bulk, forwarding: {table: inst}}
results:
  inst:
    forwarding:
      - {node: A, domain: net, destination: C, action: drop}
```

```python
from pathlib import Path

from netlab_model import Refused, ask, attach, build_model, read_document, view_digest
from ngraph.frontend import run

for admission in ("controlled", "none"):
    plain = read_document(Path("excluded-link.yaml").read_bytes(), name="excluded-link.yaml").data()
    plain["domains"]["net"]["forwarding"]["admission"] = admission
    snapshot = plain["results"]["inst"]
    snapshot["model"] = {"digest": view_digest(build_model(plain))}
    model = build_model(plain)
    request = ask(model, "recorded")
    (name,) = model.demands.address(request.demands.rows)
    study = attach(model, request, run(request)).studies[0]
    quantities = ["offered", "delivered", "dropped", "lost_path", "lost_capacity"]
    if admission == "controlled":
        quantities[1:1] = ["admitted", "unadmitted"]
    print(admission, name, {quantity: study.value(quantity, 0)[0] for quantity in quantities})

plain["results"]["inst"]["forwarding"] = [
    {"node": "A", "domain": "net", "destination": "C", "next_hops": [{"link": "L"}]},
    {"node": "C", "domain": "net", "destination": "C", "action": "receive"},
]
try:
    ask(build_model(plain), "recorded")
except Refused as error:
    (issue,) = error.refusals
    print(issue.rule, *issue.elements)
```

```text
controlled bulk/replication {'offered': 8, 'admitted': 0, 'unadmitted': 8, 'delivered': 0, 'dropped': 0, 'lost_path': 0, 'lost_capacity': 0}
none bulk/replication {'offered': 8, 'delivered': 0, 'dropped': 8, 'lost_path': 8, 'lost_capacity': 0}
rule-refused inst bulk/replication L (A, C) A
```

**Sharing within a priority.** Lower priorities are served first. Each keeps its routes, its traffic and its
reservations, and the next is placed on what is left.

Under controlled admission, each resolved pair or pooled branch takes turns of whole units by a priority key,
not a global max-min over routes. An unfinished claim with grant `x` and request `a` takes its next turn at
`(2x + 1)/(2a)`. The smallest key goes first. An exact tie goes to the first model address. A fixed program must
carry that unit on its installed split. A controller chooses the least-cost eligible next move under its declared
preferences and may cancel its own earlier flow. A claim that cannot take a unit stops for the round. After a
round the controller releases capacity it no longer uses and retries short claims. It stops when all asks are
served or a round grants nothing.

Two requests of 10 on a link of 9 receive 5 and 4. Requests of 16 and 8 on a link of 12 receive 8 and 4.
Requests of 100, 1 and 1 on a link of 2 receive 2, 0 and 0. The first two keys of the large claim, 1/200 and 3/200,
are both below 1/2, the first key of either small claim.

A pooled branch may choose among installed tails without moving its earlier choices. With a cheap and a dear tail
each reachable by a unit link, an earlier one-unit claim that can use either takes the cheap tail. A later one-unit
claim that can use only that tail gets nothing. With `none`, the constrained claim can use the cheap tail and the
other the dear tail, delivering one to each. This is a limit of the controlled rule, not a refusal.

With `admission: none`, the full requests are sent together on their installed programs. A directed link that cannot
carry all that arrives passes whole units by highest averages: each next unit goes to the demand with the largest
arrivals ÷ (units already passed + 1), and an exact tie goes to the first address. A demand's part is shared the same
way between its sources, then its entries. The rest is dropped at that link. Requests of 8 and 4 on a link of 9 keep
6 and 3. When arrival dependencies form a cycle, NetGraph updates them together starting from zero carried
traffic. A repeating period of two or exhaustion of the iteration limit is an engine failure, not a loss reading.

A priority cannot mix the two admissions.
Where forwarding chooses its routes, what a priority leaves to the next depends on the routes chosen, which the
language does not fix.

Two priorities sharing a link. `gold` is placed first; `bulk`'s rate of 4 is scaled to 8 and placed on what `gold`
left:

```yaml
# demands.yaml
network:
  nodes: {s1: {}, s2: {}, t: {}}
  links:
    s1-t: {ends: [s1, t], capacity: 10}
    s2-t: {ends: [s2, t], capacity: 2}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands:
  gold:
    priority: 0
    demands:
      pairs: {source: [s1, s2], destination: t, rate: 10, mode: pairwise}
  bulk:
    priority: 1
    scale: 2
    demands:
      b: {source: s1, destination: t, rate: 4}
questions:
  fit: {type: placement, demands: '**'}
```

```python
from netlab_model import ask, read_model

model = read_model("demands.yaml")
request = ask(model, "fit")
print(model.demands.address(request.demands.rows))
print(request.pairs.demand_units(1))
```

```text
['gold/pairs', 'bulk/b']
(10, 8)
```

The request orders the demands by priority. At `q = 1`, the pairwise demand `gold/pairs` offers 5 from each
source, and the bulk set's scale of 2 raises the rate of `bulk/b` from 4 to 8 units.

`ngraph run demands.yaml` places `gold` first. `s1` delivers 5 and `s2` delivers 2, for a total of 7.
`bulk/b` delivers 5 of its 8 on the remaining capacity of `s1-t`.

## 10. Failures and maintenance

A failure set says what may fail. A question names failure sets or policies, and each named one makes
its own study: the cases it can produce, each with its chance. Maintenance says what is drained.

**Failure set fields** (`failures`):

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `nodes`, `links`, `physical`, `domains` | selection | none | **defining**; one of them: the pool. `**` draws what can fail: leaf nodes, forwarding links, domains with a `failure` facet, every physical element; a name or `*` fails a holder whole |
| `match` | condition | none | **defining**; selects from the stated pool |
| `from` | address of a sending node | the whole link | with `links` only; selects the direction from this end of each link left after `match` |
| `any` | whole number of 1 or more, or `all` | refused where the pool has several elements | **defining**; every combination of k, or all at once; k past the pool is refused |
| `probability` | number from 0 to 1, or `steady_state` | none | **defining**; each element fails on its own with this chance, or with [the share of time it spends in repair](#failure-rates-and-availability) |
| `weight_by` | a field's path | none | **defining**; beside a numeric `any`, picks in proportion to the field's value |
| `effect` | `down` or `drop` | the mode's effect, otherwise `down` | what the selected elements do |

With no pick word, a singleton picks its only element. An empty pool is refused under every pick word. If `match` reads
a field that [campaigns](#campaigns) set, the model may have no such element yet, and each question that uses the set is
checked instead. A static question matches the values that elements have at the start, except that one asked on the
state of a run matches the [capacities](#capacity-in-a-campaign) that links have in that state. A run whose gate would
have to know other values that its campaigns change [is refused](#campaigns). A
weighted pick reads a stated weight from every selected element, refuses a missing weight and never picks an
explicit zero. `any: k` refuses a pool with fewer than k eligible elements. The chance of an exact weighted pick
sums all orders of its subset, with each successive choice proportional to the remaining weights.

For example, `{links: A-B}` picks the holder `A-B` once and fails all the wires it holds, including wires
whose ends were selected with `match`. A recursive selection such as `A-B/**` puts each forwarding wire
in the pool separately.

Use `failure_pool(model, selection)` to read the pool on an existing model without adding a failure set.

Derived column: `failure_kind` (`set`, `policy` or `group`).

**A policy** is a failure record with `modes`: alternatives, each `{weight: <number>, effect: <down or drop>,
failures: [...]}`. Its sets fail together. A set's own effect wins over its mode's effect. A mode without an
effect uses `down`. A weight is not negative, and at least one is above zero.
`expand_groups: true` on a policy also fails, in turn, every failure domain a failed thing is a direct member of.
Such a domain fails with all it contains, as when a set selects it. A domain that another holds or names is its direct
member, and what lies deeper is not. The elements that a set selects start the expansion, and shared fate comes after
it: a link that goes down with its node or cable fails no domain. A record that holds `failures` is a group of sets.

**What a case is.** A case lists the nodes, whole links and individual directions down or dropped after resolving
their consequences. A down element is removed from routing. A dropped element is still used for routing and
admission, but discards the traffic routed through it, including traffic to or from a dropped node itself. Down
wins over drop on the same element. Only a down end excuses a demand's traffic. Dropped traffic is lost to path.

A dropped place drops the nodes standing at it, and a dropped carrier drops each link that runs over it. Count
only live circuits when applying a drop. If only some of a link's live circuits would drop, the case is refused
(`not-implemented`), naming the failure record, carrier and link. Write the circuits as member links, or use `effect: down`
if routing sees the loss. Case 0 is the starting condition. In an ordinary static study it has no failures of its own.
The maintenance state's drains still apply. A [replay](#15-recorded-forwarding-tables) or a
[gate](#maintenance-in-time) can start with failures already in force.

**Exact and drawn studies.** Without `iterations`, a study is exact: every case of every mode of weight above zero,
each with its exact chance (the mode's weight over the sum, times its sets').
In a static study without a base, cases with the same consequences are combined. A study
past one million outcomes is refused (`not-implemented`). With `iterations` and `seed`, `ask` draws the study's cases.

Draw `i`, indexed from zero, seeds Python's `Random` with `[seed, i]` encoded as compact UTF-8 JSON, the same
encoding used for time process streams, whose key also names the element and `time_to_failure` or
`time_to_repair`. A [gate question](#maintenance-in-time) writes `["gate", seed]` in place of `seed`, in this key and in the
key of its demand, so its draws are independent of every run, whatever the two seeds.
The first uniform selects the first mode whose
cumulative weight strictly exceeds the uniform times the total weight. The intervals use exact weights, and
a zero-weight mode is never selected. The selected mode visits its rules in written order. Each rule visits
its candidates in resolved pool order.

- An all rule takes its pool. A probability rule takes a uniform for each candidate and fails it if that
  uniform is strictly below the exact probability, including when the probability is zero or one.
- `any: k` without weights uses `Random.sample` for k positions in pool order. A weighted draw takes one uniform
  `u` per positive-weight element and keeps the k smallest `log(-log(u)) - log(weight)` scores. An exact study
  counts subsets.

For a static study without a base, `ask` combines draws with equal consequences. Case 0 has count zero
if no draw produced the starting condition. The other cases follow in first-draw order. Each case keeps its count and the union
of its direct causes. The trace retains the first draw's index, the selected mode's index, and the picks in rule and pool order.

A triangle with three failure records, each its own study:

```yaml
# failures.yaml
network:
  nodes: {a: {}, b: {}, c: {}}
  links:
    ab: {ends: [a, b], capacity: 10}
    bc: {ends: [b, c], capacity: 10}
    ac: {ends: [a, c], capacity: 6}
failures:
  any-link: {links: '**', any: 1}
  flaky: {links: [ab, ac], probability: 0.125}
  works:
    modes:
      - {weight: 3, failures: [{links: ab}]}
      - {weight: 1, failures: [{links: [ab, bc], any: all}]}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands:
  d: {source: a, destination: c, rate: 10}
questions:
  fit: {type: placement, demands: d, failures: [any-link, flaky, works]}
```

```python
from netlab_model import ask, read_model

model = read_model("failures.yaml")
for study in ask(model, "fit").studies:
    for case, chance in enumerate(study.cases.chances):
        down = model.links.address(study.cases.links.targets_at(case))
        print(study.name, case, chance, down)
```

```text
any-link 0 0 []
any-link 1 1/3 ['ab']
any-link 2 1/3 ['ac']
any-link 3 1/3 ['bc']
flaky 0 49/64 []
flaky 1 7/64 ['ab']
flaky 2 1/64 ['ab', 'ac']
flaky 3 7/64 ['ac']
works 0 0 []
works 1 3/4 ['ab']
works 2 1/4 ['ab', 'bc']
```

`flaky` fails nothing with chance 7/8 × 7/8 = 49/64. A pick of exactly one link gives the healthy case
probability zero. The request still includes it at index 0.

With `ngraph run failures.yaml`, the demand takes the one-hop path `ac` while it is up and delivers 6.
With `ac` down and `a-b-c` still available, the demand takes that path and delivers all 10.

To compare down with drop, ask on these versions of the same triangle:

```yaml
# effect.yaml
network:
  nodes: {a: {}, b: {}, c: {}}
  links:
    ab: {ends: [a, b], capacity: 10}
    bc: {ends: [b, c], capacity: 10}
    ac: {ends: [a, c], capacity: 6}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
failures:
  cut: {links: ac}
  gray: {links: ac, effect: drop}
  gray-back: {links: ac, from: c, effect: drop}
demands:
  d: {source: a, destination: c, rate: 10}
questions:
  fit: {type: placement, demands: d, failures: [cut, gray, gray-back]}
```

```python
from netlab_model import ask, read_model

model = read_model("effect.yaml")
for study in ask(model, "fit").studies:
    cases = study.cases
    down = model.links.address(cases.links.targets_at(1))
    drop = model.links.address(cases.drop_links.targets_at(1))
    edges = [
        (model.links.addresses[link], model.nodes.addresses[sender]) for link, sender in cases.drop_edges[1]
    ]
    print(study.name, down, drop, edges)
```

```text
cut ['ac'] [] []
gray [] ['ac'] []
gray-back [] [] [('ac', 'c')]
```

`cut` routes all 10 over a–b–c. `gray` admits 6 on a–c and delivers 0. Of the 10 offered, 6 are lost to path
and 4 to capacity. `gray-back` drops only what c sends. The demand still delivers 6.

**Maintenance** (`maintenance`) plans work on network elements. A task goes through phases: it drains the element,
and it can take the element down. A hard drain excludes the element, including a node's own traffic. It does not
excuse a demand. A soft drain keeps the element available but moves traffic off it where another path exists. The
routing domain's `drain` policy realizes either action (part 8).

| Field | Value | Unwritten |
| --- | --- | --- |
| `select` | a selection of nodes, links, physical elements or domains, with `from` allowed on links | the elements of the [campaigns](#campaigns) that name the plan; a question cannot name it then. A rule cannot set it (`not-settable`) |
| `phases` | a list of phases, each until the next one starts. `[]` is work that takes nothing out of service, for campaigns | refused |

| Field of a phase | Value | Unwritten |
| --- | --- | --- |
| `after` | time from the start of the task | 0 |
| `drain` | `soft` or `hard` | write exactly one of `drain` and `effect` |
| `effect` | `down`: the elements fail with all consequences, as in a failure set | |

The first phase starts at 0 and each next one later. The last phase lasts until the end of the task. For example, an
upgrade that drains, reloads and lets routing settle before traffic returns is
`phases: [{drain: soft}, {after: 600, effect: down}, {after: 2280, drain: soft}]`. A static question has no clock,
so it asks about every effect that a task has in some phase: here drained softly, and down. A time question follows the
phases one after another.

Each selected element is one task. A holder or domain is one task and drains what it contains. A task on a physical
element, such as a cable or a site, drains the nodes and links that would be down with it. A link that would only lose
some of its circuits stays in service, and `effect: down` takes those circuits away. Tasks under way at once act
together: work on both cables of a link with one circuit on each drains that link, and takes it down once both
cables are down. If either cable is drained softly, the link is too, unless it would be down or drained hard without
that cable. A failure never extends a drain. The plan's states
are all sets of its tasks within the domains' [limits](#limits-on-unavailable-elements), in order by size, then by
typed task address. The empty set comes first. If the phases of a plan have different effects, a set of its tasks gives
a state for every combination of them, and the identity of each task ends with its effect: `soft`, `hard` or `down`.
In a state with a task that is down, the question's failures come on top of it. Case 0 is the state without failures, and
every set of causes keeps a case of its own, as on a [gate's](#maintenance-in-time) state.
A state's task identities include the plan address, the target section and the concrete target, using the link
identity from part 4 for wires. A directed target pairs that wire identity (`link`) with its sending node (`from`),
so it cannot be confused with the whole wire. Repeating an action does not apply its metric twice. Hard wins on an
element drained both ways. A node drain always includes its address. You can still drain one sending direction as a
link target. A node drain cannot remove a node from transit while leaving its address unchanged.

`maintenance: [upgrade]` asks on every allowed state. Several plans in a list may run together, and the limits count
the tasks of all of them. A name stands for every plan it finds: with `expand` a record becomes a family of plans, such as
`os[1]` and `os[2]`, and `maintenance: [os]` runs them all. Plans can have `attrs`, and a [rule](#7-rules) such as
`{maintenance: '*', set: {phases: [{drain: soft}]}}` states once what all plans share. `maintenance: {upgrade: {any: 1}}` asks on each task alone, without the empty state. A state's drains apply
to the base case and all additional failures. A drawn question draws failures, not states, and reuses the draws
in every state. Plan states have no chances. A question taking more than one million states is refused. So is a
question whose states times the cases of an exact study pass one million. Use `{plan: {any: 1}}`, a lower `max_unavailable`,
or `iterations` and `seed` for the failures. Only a [time question](#19-time-questions) reads duration, order,
windows and gates.

With soft drains on A, B and C, the following network raises the A path from metric 20 to 1020 and the B–C
path from 15 to 2015. The A path then carries all 8. With `soft: last_resort`, both paths are marked, so
ordinary cost chooses the B–C path and it carries all 8. With `phases: [{drain: hard}]`, neither path is available and
delivery is 0.

```yaml
# drain.yaml
vars: {drain-metric: 1000}
units: {resolution: 1}
network:
  nodes: {S: {}, A: {}, B: {}, C: {}, T: {}}
  links:
    sa: {ends: [S, A], capacity: 10, metric: 10}
    at: {ends: [A, T], capacity: 10, metric: 10}
    sb: {ends: [S, B], capacity: 10, metric: 5}
    bc: {ends: [B, C], capacity: 10, metric: 5}
    ct: {ends: [C, T], capacity: 10, metric: 5}
domains:
  net:
    nodes: '**'
    forwarding: {routing: shortest_paths}
    drain: {soft: {metric: $drain-metric}, hard: exclude}
maintenance:
  upgrade: {select: {nodes: [A, B, C]}, phases: [{drain: soft}]}
demands:
  d: {source: S, destination: T, rate: 8}
questions:
  fit: {type: placement, demands: d, maintenance: [upgrade]}
```

```python
from netlab_model import ask, read_model

model = read_model("drain.yaml")
state = ask(model, "fit").states[-1]
for link, sender, metric in state.metric:
    print(model.links.addresses[link], model.nodes.addresses[sender], metric)
for node, metric in state.prefix_metric:
    print("prefix", model.nodes.addresses[node], metric)
```

```text
at A 1010
bc B 1005
bc C 1005
ct C 1005
sa A 1010
sb B 1005
prefix A 1000
prefix B 1000
prefix C 1000
```

```yaml
# maintenance.yaml
network:
  nodes:
    A: {}
    B: {attrs: {site: west}}
    C: {attrs: {site: west}}
    E: {attrs: {site: east}}
    D: {}
  links:
    ab: {ends: [A, B], capacity: 10}
    bd: {ends: [B, D], capacity: 10}
    ac: {ends: [A, C], capacity: 6}
    cd: {ends: [C, D], capacity: 6}
    ae: {ends: [A, E], capacity: 6}
    ed: {ends: [E, D], capacity: 6}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths}, drain: {hard: exclude}}
  west: {nodes: {nodes: '**', match: {attrs.site: west}}, max_unavailable: {nodes: 1}}
rules:
  - {maintenance: '*', set: {phases: [{drain: hard}]}}
maintenance:
  upgrade: {select: {nodes: [B, C, E]}}
  site:
    expand: {vars: [{name: [west, east]}]}
    select: {nodes: {nodes: '**', match: {attrs.site: $name}}}
demands:
  gold: {source: A, destination: D, rate: 6}
  bulk: {source: A, destination: D, rate: 4}
questions:
  each-task: {type: placement, demands: '**', maintenance: {upgrade: {any: 1}}}
  plan-worst: {type: placement, demands: '**', maintenance: [upgrade]}
  by-site: {type: placement, demands: '**', maintenance: {site: {any: 1}}}
```

```python
from netlab_model import ask, read_model

model = read_model("maintenance.yaml")
for name in ("each-task", "plan-worst"):
    request = ask(model, name)
    print(name, [tuple(target for _, _, target in state.tasks) for state in request.states])
print([task[:3:2] for state in ask(model, "by-site").states for task in state.tasks])
```

```text
each-task [('B',), ('C',), ('E',)]
plan-worst [(), ('B',), ('C',), ('E',), ('B', 'E'), ('C', 'E')]
[('site[east]', 'E'), ('site[west]', 'B'), ('site[west]', 'C')]
```

B and C cannot be drained together. Without the limit of `west`, the plan also takes B with C and the set of all
three tasks.

Work on a cable drains the link that rides it alone, and leaves the link that has another circuit elsewhere:

```yaml
# cable-work.yaml
physical:
  x: {}
  y: {}
  duct: {ends: [x, y], length: 1}
  spare: {ends: [x, y], length: 1}
network:
  nodes: {A: {location: x}, B: {location: y}}
  links:
    whole: {ends: [A, B], capacity: 10, via: duct}
    half: {ends: [A, B], capacity: 10, via: {duct: 1, spare: 1}}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths}, drain: {soft: {metric: 100}}}
maintenance:
  dig: {select: {physical: duct}, phases: [{drain: soft}, {after: 600, effect: down}]}
demands:
  d: {source: A, destination: B, rate: 8}
questions:
  fit: {type: placement, demands: d, maintenance: {dig: {any: 1}}}
```

```python
from netlab_model import ask, read_model

model = read_model("cable-work.yaml")
request = ask(model, "fit")
for state, study in zip(request.states, request.studies):
    down = study.cases.links.targets_at(0)
    print(state.tasks[0], model.links.address(state.soft.links), model.links.address(down))
```

```text
('dig', 'physical', 'duct', 'soft') ['whole'] []
('dig', 'physical', 'duct', 'down') [] ['whole']
```

### Limits on unavailable elements

`max_unavailable` on a domain says how many of its elements may be out at the same time, whoever takes them out:

| Field | Counts | Unwritten |
| --- | --- | --- |
| `nodes` | leaf nodes the domain contains, at any depth | no limit |
| `links` | forwarding links it contains: wires and links that hold none | no limit |
| `domains` | the domains it holds or lists itself | no limit |
| `counts` | a list of `failures`, `maintenance` and `health`: what uses the limit | all three |

A limit is a whole number or a share of all such elements, for example `10%`. A share rounds down: 10% of 25 is 2. A
domain that limits a kind it contains none of is refused.

A failed or dropping element is out. A task uses the limit for all that would be down if its element were, from
its start to its end and in every phase: a node uses it for its links too. So does a health policy that drains a
group. Tasks, drained groups and failures that take an element down only together use the limit for it too, if
`counts` names the source of each. An element out for several reasons counts once. A held domain is out when all its leaf nodes are, and
all its links that end at none of them. Without any node or link, its physical elements decide.

Static questions apply the limits that count `maintenance` to the sets of tasks. Time questions apply all of them to
each start ([maintenance in time](#maintenance-in-time)). Limits of overlapping domains all hold.

### Failure rates and availability

Cable cuts are usually counted per length and time, for example one cut per 1000 km per year. Write that count as
a `rate` in `time_to_failure` of a physical element, instead of `mean`:

| Field of `rate` | Value | Notes |
| --- | --- | --- |
| `events` | number of 0 or more | failures counted |
| `length` | positive number | along this length, in `units.length` |
| `duration` | positive number | over this time, in `units.time` |

All three are required, and no rate is assumed when none is written. An element of its own `length` L gets the mean
time to failure `duration × length / (events × L)`. A chain has the summed length of its segments. Failures at a
rate are independent of the past, so the distribution is `exponential` and no other can be written. An element of
length zero, or a rate of zero events, never fails. An element without a length is refused, and so are a chain and
one of its segments selected together, whose shared length would fail twice. Nodes and links have no length of their
own: put the rate on the physical element they use.

`probability: steady_state` turns the same two facts into the chance that an element is in repair at a moment chosen
at random long after the start: `R / (M + R)`, with M the mean time to failure and R the mean time to repair. Only
the means count, whatever the distributions are. It works on nodes, links and physical elements, and refuses one
without `time_to_failure` or `time_to_repair`. The sets that one mode of a policy draws together must not count a
failure twice either: two of them with `steady_state` cannot select the same element, nor a chain and its segment at a
rate. Elements fail independently of each other, so state a cause shared by
several, such as a common duct, as a physical element of its own. An exact study of more than 19 elements that can
fail passes the limit of one million outcomes: write `iterations` and `seed`.

Two routes, 100 km and 250 km, cut once per 1000 km per year and repaired in 9 hours:

```yaml
# cuts.yaml
units: {length: km, time: s}
physical:
  west: {}
  east: {}
  short: {ends: [west, east], length: 100, attrs: {kind: cable}}
  long: {ends: [west, east], length: 250, attrs: {kind: cable}}
network:
  nodes: {a: {location: west}, b: {location: east}}
  links:
    direct: {ends: [a, b], capacity: 10, via: short}
    detour: {ends: [a, b], capacity: 10, via: long}
rules:
  - physical: '**'
    match: {attrs.kind: cable}
    set:
      time_to_failure: {rate: {events: 1, length: 1000, duration: 31536000}}
      time_to_repair: {mean: 32400, distribution: constant}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands: {d: {source: a, destination: b, rate: 15}}
failures:
  cuts: {physical: '**', match: {attrs.kind: cable}, probability: steady_state}
questions:
  fit: {type: placement, demands: d, failures: cuts}
```

```python
from netlab_model import ask, read_model

model = read_model("cuts.yaml")
(study,) = ask(model, "fit").studies
for case, chance in enumerate(study.cases.chances):
    print(model.links.address(study.cases.links.targets_at(case)), f"{float(chance):.4g}")
```

```text
[] 0.9996
['detour'] 0.0002568
['detour', 'direct'] 2.638e-08
['direct'] 0.0001027
```

The short cable fails once in 31536000 × 1000 / 100 = 315360000 s, ten years, and is in repair for
32400 / (315360000 + 32400) = 0.0001027 of the time.

## 11. Questions

`ask(model, name)` builds the request for one question. NetGraph solves static questions.
Use `ngraph run MODEL` for a model of static questions, or pass the request to the
[Python solver](results.md#asking-a-question). NetLab-Sim runs [time questions](#19-time-questions).
A record holding `questions` groups questions that are asked individually.

| `type` | Asks | Answered by |
| --- | --- | --- |
| `placement` | where demands go: offered, delivered and lost per demand and case | NetGraph, also for a recorded table (part 15) |
| `max_flow` | the maximum flow from `source` to `destination` in each case | NetGraph |
| `max_scale` | the largest whole multiple of `resolution`, at most `up_to` when written, at which the demands fit in a case; with `failures` or `maintenance`, the least of the cases' factors. Multiply each rate by its effective demand scale and the candidate factor, then round up once to whole units of `q`. The factor fits only if placement delivers every non-excused share without loss at that resolution | NetGraph |
| `loss_over_time` | lost traffic, demand downtime and the progress of a timed run | NetLab-Sim (part 19) |

Cost and power are a function of the model, `model_cost(model)` (part 13), and network statistics a function of the
network; `ngraph inspect MODEL` prints both. Neither is a question. Paths are a reading of a placement. How much a
flow depends on one link is a `max_flow` over a failure set that fails each link alone.

A `max_flow` is the network's capacity between its ends, whatever forwarding the domains write: the largest flow the
links of the case can carry from the sources to the destinations, split freely. Where several such flows exist, the
one placed is cheapest by the declared metrics (part 4). It reads no routing domain's `forwarding` or `meshes` and
needs no routing domain; it reads `transit` (part 8). Read the traffic a particular forwarding carries from
the placement of that traffic. `max_scale` answers a dimensionless scale factor.

A `max_flow` question can state its own `exclude` using the [same items as a demand](#keeping-traffic-off-named-paths).
Its written and rule contributions are united after all rules. The restriction applies to every pair and case,
including the native healthy reading. Excluding any leaf of an actual pair is refused at `ask`. Placement and
maximum scale read the exclusions on the demands they ask.

A stated `demands` selection, in the question or supplied by a rule, must select at least one demand leaf
after expanding its groups. Otherwise the model refuses it with `selection-finds-nothing`. A selected leaf
with zero rate or zero scale counts. Loading a saved model also refuses a stated selection with no leaves.

**Question fields** (`questions`). Each type takes the fields its row names; another field is refused.

| Field | Value | Unwritten | Types | Notes |
| --- | --- | --- | --- | --- |
| `type` | `placement`, `max_flow`, `max_scale` or `loss_over_time` | refused | all | **defining** |
| `demands` | selection of demands | refused | all except `max_flow` | `'**'` takes every demand |
| `source`, `destination` | selection of nodes, with `group_by: <field>` allowed | refused | `max_flow` | their leaves |
| `mode` | `combine` or `pairwise` | refused where an end has several leaves | `max_flow` | one pooled answer per branch, or one answer per leaf pair within a branch |
| `group_mode` | `per_group` or `group_pairwise` | refused where both ends are grouped | `max_flow` | written only where both ends are grouped |
| `exclude` | one capture target item or a list of them | nothing excluded | `max_flow` | fixed across all cases and pairs |
| `failures` | names of failure sets or policies | the healthy case only | all | each name makes a study (part 10) |
| `iterations`, `seed` | positive whole count and nonnegative whole seed | an exact study | all | write both for a drawn study with `failures`, `random_failures` or [drawn demand](#uncertain-demand) |
| `horizon` | finite positive time | refused | `loss_over_time` | exclusive end of the run |
| `quiet_time` | finite time of 0 or more, less than `horizon` | 0 | `loss_over_time` | how long a run stays without events before it counts as settled (part 19) |
| `finish_by` | finite time above 0, up to `horizon` | no deadline | `loss_over_time` with `maintenance` or `campaigns` | when all work must be over, every task and every campaign: the answer gives the share of runs that met it ([maintenance in time](#maintenance-in-time)) |
| `controller_phase` | `worst`, `mean`, or a finite positive time of at most the controller's period | `worst` | `loss_over_time` | from time zero to the controller's first read: a whole period, half a period or the time written ([tunnels in time](#tunnels-in-time)) |
| `outages` | list of `{failures, start, end, notice}`, where `notice` is [how long ahead the outage is announced](#announced-outages); for [failures by value](#failures-that-follow-a-value) also `while`, `after` and `time_to_repair` | no fixed outages | `loss_over_time` | each set must state one outcome (part 19), except by value |
| `random_failures` | element selection | no failure processes | `loss_over_time` | requires `iterations` and `seed` |
| `campaigns` | a list of names of campaigns | none | `loss_over_time` | which [campaigns](#campaigns) run |
| `maintenance` | a list of maintenance names, or a map from a name to `{any: 1}` | none | all | plan states for a static question, timed tasks for a time question (part 19) |
| `forwarding` | `{from: <question>}`, `{table: <result>}` or `{table: [<results>]}` | the forwarding each case computes | `placement` | which forwarding the placement delivers on (below) |
| `scale` | finite positive number, or the name of a `max_scale` question | 1 | `placement` | multiplies the already scaled demand rates |
| `max_loss` | quantity in the unit of rate, or a list of `{demands, limit}` | no bound | `placement` | part 12 |
| `max_loss_ratio` | number of 0 or more, or a list of `{demands, limit}` | no bound | `placement` | part 12 |
| `max_excused` | quantity in the unit of rate, or a list of `{demands, limit}` | no bound | `placement` | part 12 |
| `max_utilization` | number of 0 or more | no bound | `placement` | part 12 |
| `max_delay` | nonnegative time, or a list of `{demands, limit}` | no bound | `placement` | [Delay bound](#delay-bound) |
| `delay_percentile` | percentage above 0 and at most 100 | 100 with `max_delay` | `placement` | requires `max_delay` |
| `resolution` | finite positive number | refused when asked | `max_scale` | the step of the answer: every factor is a whole multiple of it |
| `up_to` | finite positive whole multiple of `resolution` | no bound | `max_scale` | the largest factor the answer may reach |

Derived column: `is_group`.

**Scaling a placement.** Write `scale: 1.25` to ask for 25% more traffic. Write `scale: most` to scale by the factor
of the `max_scale` question `most`, whose answer is supplied to `ask` with `answers=`. The request uses the answer's
quantum and reports a fixed resolution. A different written fixed resolution is refused. A literal placement scale
does not inherit a quantum. The amount offered is the rate
times the effective scale of the demand times the scale of the placement; the scales of nested demand sets
multiply. To combine a literal with a question's factor, write the literal on the demand set and the name on the
placement. To offer zero, write `scale: 0` on the demand or its set. For conversion to units, see part 16.
If a `combine` branch still has several leaves at either end after grouping and uses `admission: none`,
write a literal placement scale. A search reference is refused.

**The largest scale.** A `max_scale` question states `resolution`, the step of its answer, and may state `up_to`,
a whole multiple of `resolution`. A case's factor is the largest whole multiple of `resolution`, at most `up_to` when
written, at which the demands fit in that case. With `resolution: 0.25` and `up_to: 3`, the factors a case can
answer are 1/4, 1/2, ... 3; if the demands fit up to 1.3 and no further, the case answers 5/4. NetGraph judges each
case on its own. A `max_scale` with `failures` or `maintenance` answers the least of the factors of the cases it
judges: each plan state's base and every case with positive chance or draw count. The least factor fits in the cases that give
it, and each study gives its cases' factors. A case has no feasible factor if none of the allowed multiples fits.
The answer then has no scale, and a placement that reads it is refused, naming the question. A case in which every
multiple fits, such as one whose failures excuse every demand, limits nothing and takes no part in the least factor.
Only when no case it judges is limited, and `up_to` is not written, is the question refused; write `up_to` to bound
it. The factor is the largest multiple that fits, not the largest below which every multiple fits: where routing or
admission change with the amounts, a smaller factor can fail where a larger one fits. How the solver finds the
factor is its own: the model states the grid, leaving the search algorithm to the solver.

When all eligible next-hop weights at a router are zero, the largest scale can depend on the bandwidth quantum.
A coarse quantum can leave the branch leading to that router with a zero share at a factor that fails with finer
units. Use `units.resolution: auto` to check the scale at the quantum chosen from the model's rates and capacities.

**Maximum flow between groups.** An end groups its leaves by one readable field, as in part 9: a leaf of a grouped
end without the field is refused (write a `match` to leave it out). An ungrouped end is one group without a label.
With `group_by` on one end only, each of its groups is one branch to the other end's leaves. With `group_by` on both
ends, `group_mode` chooses the branches:

| `group_mode` | Branches |
| --- | --- |
| `per_group` | Each label shared by both ends. |
| `group_pairwise` | Each ordered source–destination group pair with different labels. |

`combine` pools each branch's ends, which must be disjoint. `pairwise` asks for each ordered leaf pair in the branch,
with zero for a leaf to itself. Each pair reads the full capacity of the case. Branches follow group label order and
leaf pairs follow source and then destination address within a branch. A grouping that gives no branch is refused,
naming the ends and the field.

**Maintenance on a question.** A question that names maintenance is asked on every plan state it names. Each state
is a base: its drains, and the elements its work has taken down, are in force in every case, the case without failures included, and the question's failures
fail more on top of it. `maintenance: [upgrade]` takes every state of `upgrade` (part 10): every set of its tasks
that the domains' limits allow at once, the empty set included. `maintenance: {upgrade: {any: 1}}` takes each task
alone, whatever the limits. A list of several records takes every set of all their tasks within the limits; a map of several takes each task of each record alone. A map's value other than `{any: 1}` is
refused. States are taken in their order (part 10), and an answer names the state of each study (results, "A
study").

A state carries no chance: no reading averages over states, and every state counts in a verdict (part 12). A study's
chances are those of its failures within its state. A drawn question takes every state too: `iterations` and `seed`
draw the failures, the same draws in each state, so its verdict is about every state and the failure cases drawn.
Where the states pass one million, or the states times the cases of an exact study do, the question is refused,
naming it (`not-implemented`): write `{upgrade: {any: 1}}`, tighter `limits`, or `iterations` and `seed` for the cases.
For all verdicts and scale aggregates, an eligible failure case means positive exact chance in an exact study,
or positive occurrence count in a drawn study. The base control is always included.

**Forwarding.** How traffic is routed belongs to the network: part 8 writes it on routing domains. A question's
`forwarding` says only which forwarding its placement delivers on in each case. Unwritten, routing computes on the
case and delivery uses that installation. `{from: q}` evaluates the compatible placement q on the target plan state's
base before its failures, then delivers its installed programs and source injections through the target case.
The target supplies the drains in force. Resolve the same effective roster, scale and quantum. The producer may
compute forwarding or use a recorded table. For a recorded source, use its rows and the capture's injection rule
(part 15). A producer cannot write `failures`, `maintenance` or its own `from`. A producer that does so, a
missing or incompatible producer, and a dependency cycle are refused at the referring field
(`invalid-question`). The producer's stored answer is not an input.
Use `{table: <result>}` to replay one capture, or `{table: [<results>]}` to match captures to the study's
routed conditions (part 15).

**What a run keeps.** An answer keeps what it needs and the witness of its verdict (part 12). Loads by direction, by
mesh or by flow, drops by edge, a minimum cut and NetGraph's other readings are kept when the run asks for them, with
`run(request, outputs=...)` or the same option of `ngraph run`. What is kept never changes a value.

Two maximum flows and the largest scale of a demand, read back by a placement:

```yaml
# questions.yaml
network:
  nodes: {a: {}, b: {}, c: {}, d: {}}
  links:
    ab: {ends: [a, b], capacity: 10}
    bd: {ends: [b, d], capacity: 4}
    ac: {ends: [a, c], capacity: 3}
    cd: {ends: [c, d], capacity: 8}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths}}
demands:
  ad: {source: a, destination: d, rate: 2}
failures:
  any-link: {links: '**', any: 1}
questions:
  flow: {type: max_flow, source: a, destination: d}
  each: {type: max_flow, source: [a, b], destination: d, mode: pairwise}
  most: {type: max_scale, demands: ad, resolution: 0.5}
  worst: {type: max_scale, demands: ad, failures: [any-link], resolution: 0.5, up_to: 4}
  scaled: {type: placement, demands: ad, scale: most}
```

```python
from netlab_model import ask, question_order, read_model

model = read_model("questions.yaml")
for name in ("flow", "each"):
    flow = ask(model, name).flows
    print(name, flow.mode, model.nodes.address(flow.source), model.nodes.address(flow.destination))
print(question_order(model, ["scaled"]))
```

```text
flow combine ['a'] ['d']
each pairwise ['a', 'b'] ['d']
('most', 'scaled')
```

`ngraph run questions.yaml` answers the flow questions and runs `most` before `scaled`. The cut `{bd, ac}` limits each
source to 7, and the equal split of `ad` over its two paths limits `most` to 3: 6 in all, 3 through each path. Under
one link down, `ad` keeps one path: 3 with `ab` or `bd` down, 4 with `ac` or `cd` down, so `worst` is 3/2.

This model asks for 25% more traffic and prepares maximum-flow pairs by site and by rack. The example reads the
requested rates in whole units at `q = 1`.

```yaml
# growth-and-capacity.yaml
network:
  nodes:
    a1: {attrs: {site: A, rack: r1}}
    a2: {attrs: {site: A, rack: r2}}
    t: {}
    u: {}
  links:
    w1: {ends: [a1, t], capacity: 2}
    w2: {ends: [a2, t], capacity: 10}
    tu: {ends: [t, u], capacity: 100}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths}}
demands:
  plain: {source: t, destination: u, rate: 12}
  grown:
    scale: 2
    demands:
      traffic: {source: t, destination: u, rate: 12}
questions:
  growth: {type: placement, demands: plain, scale: 1.25}
  double_growth: {type: placement, demands: grown, scale: 1.25}
  by_site: {type: max_flow, source: {nodes: [a1, a2], group_by: attrs.site}, destination: t, mode: combine}
  by_rack: {type: max_flow, source: {nodes: [a1, a2], group_by: attrs.rack}, destination: t, mode: combine}
```

```python
from netlab_model import ask, read_model

model = read_model("growth-and-capacity.yaml")
for name in ("growth", "double_growth"):
    request = ask(model, name)
    print(request.pairs.demand_units(1))
for name in ("by_site", "by_rack"):
    flow = ask(model, name).flows
    print(
        [
            (model.nodes.address(source), model.nodes.address(destination))
            for source, destination in flow.pairs
        ]
    )
```

```text
(15,)
(30,)
[(['a1', 'a2'], ['t'])]
[(['a1'], ['t']), (['a2'], ['t'])]
```

## 12. Bounds and the verdict

A placement may bound how much of its traffic is lost, how full a link may be and how much traffic arrives in time. The bound is written on the
question, and its answer then carries a verdict.

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `max_loss` | quantity in the unit of rate, or a list of `{demands, limit}` | no bound | bounds the sum of `offered − delivered` in each case, over all the question's demands or over those an entry selects; excused traffic (an end that is down) is not lost |
| `max_loss_ratio` | number of 0 or more, or a list of `{demands, limit}` | no bound | bounds that sum divided by the sum of `offered` in the same case; 0.01 is 1%. It holds where nothing is offered, which does not show that the ends are connected: traffic of an end that is down is excused, not offered |
| `max_excused` | quantity in the unit of rate, or a list of `{demands, limit}` | no bound | bounds the sum of `excused` in each case: the traffic whose source or destination is down. `max_loss: 0` holds when the servers of a class are down, because nothing is offered to them, and `max_excused: 0` does not |
| `max_utilization` | number of 0 or more | no bound | the highest share of a direction's capacity the question's whole placement may fill, in each case; an exact zero is not compared, and a positive capacity below one unit is refused (part 16) |

**Limits by class.** Losses do not all matter equally. A list gives each selection of demands its own limit:

```yaml
# class-limits.yaml
network:
  nodes: {A: {}, B: {}}
  links:
    ab: {ends: [A, B], capacity: 100}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths}}
demands:
  voice: {source: A, destination: B, rate: 10, priority: 0}
  web: {source: A, destination: B, rate: 40, priority: 1}
  bulk: {source: A, destination: B, rate: 60, priority: 2}
  scraps: {source: A, destination: B, rate: 20, priority: 3}
questions:
  fit:
    type: placement
    demands: '**'
    max_loss_ratio:
      - {demands: {match: {priority: {'<=': 1}}}, limit: 0.01}
      - {demands: bulk, limit: 0.2}
    max_excused:
      - {demands: voice, limit: 0}
```

```python
from netlab_model import ask, read_model

model = read_model("class-limits.yaml")
request = ask(model, "fit")
names = model.demands.address(request.demands.rows)
for bound in (*request.max_loss_ratio, *request.max_excused):
    print(bound.key, bound.limit, [names[position] for position in bound.positions])
```

```text
0 1/100 ['voice', 'web']
1 1/5 ['bulk']
0 0 ['voice']
```

`voice` and `web` may lose 1% together, and `bulk` 20%. Of the 100 that the link carries, `voice` and `web` take 50 and
`bulk` the other 50 of its 60: it loses 1/6 and the answer is `held`. `scraps` loses everything and breaks no limit.
If B went down, nothing would be offered or lost, and only `max_excused` would break: 10 of `voice` against 0.
`demands` is a selection as in the question; a set stands for its demands. A selection that finds none of the
question's demands is refused (`selection-finds-nothing`). Selections may overlap, and each limit is checked. A
demand with no written or inherited `priority` matches no condition on it. A value equal to its bound meets it.

Every bound reads the one placement of all the question's demands and does not change it: only a lower
`priority` number lets one class take capacity before another (part 9).

**The verdict.** A question with a bound is `held` when every case it judges meets every bound, and `violated` when
one breaks one. For each plan state the question judges the starting case, regardless of its chance
or draw count. It also judges each failure case with positive chance in an exact study or positive occurrences in a
drawn study. `violating` lists every break, in the order of the
states, the studies and their cases: the state, the study and the case; the bound; the demands or the direction it
was read on; the value and the limit. For `max_utilization` the direction is the fullest one of the case, the first
in typed model-address order among equals. Within a case the rows list `max_loss` breaks in the order of its list,
then `max_loss_ratio`, `max_excused`, `max_utilization` and `max_delay` breaks. `key` is the place of the limit in its list, from zero. A single number covers all the question's demands. The list is the witness of the verdict, and what a run keeps (part 11) never removes
it. A bound reads the successful placement of each eligible case. A question without a bound has no verdict and an empty list. If NetGraph cannot forward a case that a bound must judge, `attach` raises `BoundRefused`
with the state, study and case (`engine-refused`). To bound the base and its failures differently, ask two questions.

### Delay bound

With `units: {time: ms}`, write `max_delay: [{demands: ac, limit: 10}]` and `delay_percentile: 95` to require at least 95%
of the offer of `ac` to arrive on paths taking at most 10 ms in each judged case. This is
[one-way propagation delay](#propagation-delay), not the routing metric. A number applies to all of the
question's demands. A list gives one group per entry, as for `max_loss`. One percentile applies
to every group. If omitted it is 100. Writing it without `max_delay` is refused (`presence`).
Outside a [maintenance gate](#maintenance-in-time), an empty list states
no bound. With an empty `max_delay` list, an otherwise valid `delay_percentile` has no group to apply to.

Count the offered volume after excused traffic has been taken out. Count as within only the volume delivered
over paths at or below the time limit. If 94 of 100 offered units arrive in time and six are lost, the bound at
95% is violated. The violation reports the late-or-lost share (`value` is 3/50) and the permitted share
(`limit` is 1/20). If 95 arrive in time it holds, including at the exact time limit. A group with nothing
offered holds and has no share.

Before asking the solver, the module requires a delay for every direction of every forwarding link, including
links the bounded demands might not use. A solver refusal of the count in a judged case gives no verdict
(`engine-refused`). A refusal in a case that does not count is retained but ignored. See
[solver records](results.md#for-solver-front-ends) for the counts and refusals.

```yaml
# bounds.yaml
units: {time: ms}
network:
  nodes: {A: {}, B: {}, C: {}}
  links:
    ab-small: {ends: [A, B], capacity: 4, delay: 4}
    ab-large: {ends: [A, B], capacity: 6, delay: 6}
    bc: {ends: [B, C], capacity: 8, delay: 4}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths}, drain: {hard: exclude}}
demands:
  ac: {source: A, destination: C, rate: 9}
failures:
  any-link: {links: '**', any: 1}
maintenance:
  swap: {select: {links: [ab-small, ab-large]}, phases: [{drain: hard}]}
questions:
  survive-one-cut: {type: placement, demands: ac, failures: [any-link], max_loss: 5}
  each-swap: {type: placement, demands: ac, maintenance: {swap: {any: 1}}, max_loss: 5}
  whole-swap: {type: placement, demands: ac, maintenance: [swap], max_loss: 5}
  in-time: {type: placement, demands: ac, max_delay: [{demands: ac, limit: 10}], delay_percentile: 95}
```

```python
from netlab_model import ask, read_model

model = read_model("bounds.yaml")
for name in ("survive-one-cut", "each-swap", "whole-swap"):
    request = ask(model, name)
    states = [tuple(task[2] for task in state.tasks) for state in request.states]
    print(name, request.max_loss[0].limit, states, [len(study.cases.causes) for study in request.studies])
request = ask(model, "in-time")
print(request.network.units.time, request.delay_percentile, request.delay_bounds[0])
```

```text
survive-one-cut 5 [()] [4]
each-swap 5 [('ab-large',), ('ab-small',)] [1, 1]
whole-swap 5 [(), ('ab-large',), ('ab-small',), ('ab-large', 'ab-small')] [1, 1, 1, 1]
ms 95 DemandBound(key=0, limit=10, positions=(0,))
```

The cases of `any-link` are the healthy case, then `ab-large`, `ab-small` and `bc` down. Healthy, the equal split
over the two A–B links admits 8 of the 9. Cutting an A–B link loses 5 or 3; cutting `bc` leaves no path and loses
all 9, so case 3 breaks the bound and NetGraph answers `violated`. `each-swap` drains each A–B link alone and loses 5 or 3: it holds. `whole-swap`
takes the four states of `swap`: no link, either link, and both; with both drained no path is left and 9 are lost.
With a domain `bundle: {links: [ab-small, ab-large], max_unavailable: {links: 1}}` the last state is gone, and it holds.

## 13. Equipment and cost

`model_cost(model)` gives the model's equipment, price and power at every hierarchy level. It does not need a
question or an engine.

| Component field | Unwritten | Meaning |
| --- | --- | --- |
| `capex` | none | price of one unit, exclusive with `capex_per_length` |
| `capex_per_length` | none | price per unit of the model's length, for physical elements |
| `power`, `power_max` | none | typical and maximum power of one unit, in watts |

The four fields accept nonnegative numbers. Use zero for a free or passive component. A negative value
is refused at its field when the model is read, even if the component is not installed.

A component's other facts go under `attrs`. A node's `hardware: {component: C, count: n, default_optic: O}` states
its platform. A forwarding link's `hardware` gives one optic specification or a map keyed by addresses of its
ends. An address within one end's selection reaches that node. Two different specs for the same end are refused.
Where a link leaves an end unsaid, the node's `default_optic` can give it one. An optic at a node without a platform
is listed apart and excluded from totals. A physical element's `hardware` gives its component.

Use `installed_equipment(model)` to read platforms and wire-end components without price or power
data. Each row gives the model node and component rows, the wire row for optics, and the count.
For example, this model has no prices. It installs four modules at each expanded end and uses
one default optic on the other end of each wire.

```yaml
# equipment.yaml
components: {Box: {}, O: {}, Default: {}}
network:
  nodes:
    a: {hardware: {component: Box, default_optic: Default}}
    b: {count: 2}
  links:
    l:
      expand: {vars: [{k: [1, 2]}]}
      ends: [a, "b[$k]"]
      capacity: 10
      hardware: {"b[$k]": {component: O, count: 4}}
```

```python
from netlab_model import installed_equipment, read_model

model = read_model("equipment.yaml")
for item in installed_equipment(model):
    if item.link is not None:
        print(model.nodes.addresses[item.node], model.components.addresses[item.component], item.count)
```

```text
a Default 1
b[1] O 4
a Default 1
b[2] O 4
```

The reading includes optics at nodes without a platform.

A cost needs a price and both power facts for each piece of installed or apart equipment, plus the length of every
physical element priced by length. A missing fact refuses the cost (`missing-fact`).
An element with no equipment adds nothing.

```yaml
# cost.yaml
components:
  Chassis: {capex: 40000, power: 500, power_max: 650}
  Optic100: {capex: 800, power: 4, power_max: 5}
  Fibre: {capex_per_length: 1000, power: 0, power_max: 0}
physical:
  DC1: {}
  DC2: {}
  span: {ends: [DC1, DC2], length: 12, hardware: {component: Fibre}}
network:
  nodes:
    site1: {location: DC1, nodes: {r: {hardware: {component: Chassis}}}}
    site2: {location: DC2, nodes: {r: {hardware: {component: Chassis}}, spare: {}}}
  links:
    wan: {ends: [site1/r, site2/r], capacity: 100, via: span, hardware: {component: Optic100}}
```

```python
from netlab_model import model_cost, read_model

cost = model_cost(read_model("cost.yaml"))
print(cost.capex, cost.power, cost.power_max)
for row in cost.rows:
    if row.level <= 1:
        print(row.level, repr(row.path), row.platform_capex, row.optics_capex)
```

```text
93600 1008 1310
0 '' 80000 1600
1 'site1' 40000 800
1 'site2' 40000 800
```

Two chassis (80 000), two optics (1 600) and 12 km of fibre (12 000) make 93 600. `site2/spare` has no hardware.
For the same model expressed in metres, write the span as 12,000 and its price per length as 1. The cost is unchanged.

## 15. Recorded forwarding tables

Record a forwarding from a controller, a router dump or a simulator in `results`. A placement that names the
table walks its installed next hops without computing routes. The view digest binds the table to the network and domains
on which it was recorded. Compare forwardings by their bound rows, regardless of record or row order.

| Field | What to write |
| --- | --- |
| `model` | `{digest: 'sha256:...', producer: <text>}`. The digest must equal `view_digest(model)`. The producer is optional. |
| `case` | The routed condition of the capture. Use `down` for nodes, links and directions down, `circuits` for circuits down, and `drain: {soft: [...], hard: [...]}` for drains in force. Omit empty fields. |
| `offers` | `{q: <quantum>, rows: [{demand, expansion, sources: [{node, units}]}]}`. Give the capture quantum in the model's rate unit, for example `'1/2'`, and whole nonnegative units. |
| `forwarding` | A list of rows, described below. |

An offer binds to a demand position, a leaf within that demand, and a source in that leaf. The `demand` address
identifies the position in the question's demand list. `expansion` is the leaf's index within that demand in
request-tree order, as in `Study.leaves`, and is zero for a sole leaf. Each `sources` entry names its source
node. Match each leaf and source exactly once, including zero offers. Replay may walk addresses in another
order, but the offer stays bound to its leaf.

In `down` and the drain lists, write the address of a node or link, or a selection if the same name exists
in both sections. Write `{links: ab, from: a}` for a sending direction. Add `to` to identify a specific wire
when a record makes several. To select a whole wire of such a record, write `{links: fan, ends: [s, a]}`
without `from` or `to`. A `to` without `from` is refused. Write circuit losses as `circuits: [{link: ab, carriers: {p: 2}}]`. For a
specific wire of a multiwire record, the `link` value is `{link: fan, from: s, to: a}`. Drop failures change
delivery only and are not part of a capture condition.

Each row states `node`, `domain`, `destination` and one action. `hand_to` passes traffic to another domain
at that device. `action: drop` discards it and `action: receive` delivers it at the destination. Write
`next_hops` as a list, for example `[{link: ab}, {link: ac, weight: 3}]`. Use `{link, from, to}` in a hop
to name one wire of a record that makes several. A row over several leaves binds at every leaf. A missing
router or local hop at any of them is refused, as are two rows with the same bound key.

Weights are whole numbers and default to one. Each next unit goes to the hop with the largest weight divided
by one plus the units it already has. Ties use the far device's address and then the link's address. One unit
over weights 1 and 3 goes to the second hop. If all weights are zero, traffic reaching the row is lost there.

A placement writes `forwarding: {table: <name>}` to keep one table through the target cases. It sends the
recorded offers or admits once in the capture using the carrying forwarding or mesh's admission. Without
failures, a single replay uses its capture's failures as the case; a named plan supplies target drains.
Hard drains remove installed members at their sending devices. Soft drains do not alter an installed
table. A visible failure removes a local failed member where `local_repair` is on and another member
remains. A drop retains the split. When no eligible hop remains, traffic is lost there.
A table holds no tunnels, so `switchover` plays no part in a replay: a visible failure is handled by the
router that holds the failed member, by its `local_repair`.
`ask` checks the table and walks it in each case, and NetGraph replays those walks. Rows of one priority that
reach a full direction share it by highest averages, and only the units it passes go on.

For a restricted demand, `ask` also checks the table once, independently of its failures and drains.
It follows positive-weight hops and same-device `hand_to` from each flow's source in its ingress domain.
A reachable hop over an excluded link or direction, or into an excluded node, refuses the table at that row,
naming the table, demand and sending direction. Zero-weight hops and unreachable rows do not carry the demand.
The same check applies when `forwarding.from` replays a recorded table, including under a WCMP domain.

With `forwarding: {table: [<names>]}`, list exactly one capture for every routed condition, including the
conditions with plan drains. Missing and ambiguous matches are refused. At `resolution: auto` NetGraph
chooses `q`. The replay quantum must match the capture's quantum if it states offers.
Use `read_results(path)` and `ask(model, name, results=...)` for tables in a separate file.
`forwarding_records` writes an answer's replayed captures in that form.

For a demand from `s` whose destinations are grouped by label, `t2` has label `a` and `t1` has label `b`.
The request tree puts `t2` first. The offer for expansion 0 therefore sends 7 on `s-t2`, and expansion 1
sends 2 on `s-t1`, even though replay walks `t1` first.

```yaml
# replay-offers.yaml
units: {resolution: 1}
network:
  nodes:
    s: {}
    t1: {attrs: {g: b}}
    t2: {attrs: {g: a}}
  links:
    s-t1: {ends: [s, t1], capacity: 10}
    s-t2: {ends: [s, t2], capacity: 10}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths, admission: none}}}
demands:
  d:
    source: s
    destination: {nodes: [t1, t2], group_by: attrs.g}
    mode: combine
    rate: 18
questions:
  fit: {type: placement, demands: d, forwarding: {table: installed}}
results:
  installed:
    model: {digest: 'sha256:59a41ca436200f8f97c075267e3630a49254b2e6fc039f776144fd0ed479ff55'}
    forwarding:
      - {node: s, domain: net, destination: t1, next_hops: [{link: s-t1}]}
      - {node: t1, domain: net, destination: t1, action: receive}
      - {node: s, domain: net, destination: t2, next_hops: [{link: s-t2}]}
      - {node: t2, domain: net, destination: t2, action: receive}
    offers:
      q: 1
      rows:
        - {demand: d, expansion: 0, sources: [{node: s, units: 7}]}
        - {demand: d, expansion: 1, sources: [{node: s, units: 2}]}
```

```python
from netlab_model import ask, attach, read_model
from ngraph import Outputs
from ngraph.frontend import run

model = read_model("replay-offers.yaml")
request = ask(model, "fit")
(study,) = attach(model, request, run(request, outputs=Outputs(loads=True))).studies
(source,) = model.nodes.rows(["s"])
rows = model.links.rows(["s-t1", "s-t2"])
for wire, loads in zip(model.links.address(rows), study.loads(0, rows), strict=True):
    print(wire, loads[int(source)])
```

```text
s-t1 2
s-t2 7
```

A demand of 8 from `s` to `t` across two routing domains. With `p` down, the recorded table sends it from `b` over
`qlink`, which holds 4:

```yaml
# replay.yaml
units: {resolution: 1}
network:
  nodes: {s: {}, b: {}, t: {}}
  links:
    sb: {ends: [s, b], capacity: 10}
    p: {ends: [b, t], capacity: 6}
    qlink: {ends: [b, t], capacity: 4}
domains:
  amber:
    nodes: [s, b]
    links: [sb]
    forwarding: {routing: shortest_paths}
    meshes:
      uncontrolled: {demands: full-traffic, count: 1, routing: centralized_te, admission: none}
  blue: {nodes: [b, t], links: [p, qlink], transit: false, forwarding: {routing: shortest_paths}}
demands:
  traffic: {source: s, destination: t, rate: 8}
  full-traffic: {source: s, destination: t, rate: 8}
results:
  cut:
    model: {digest: 'sha256:bb7cef8995cea367ffd99c759d19ed48eeeb4ef7eb4333e0ff985fbae3d18c54'}
    case: {down: [p]}
    forwarding:
      - {node: s, domain: amber, destination: t, next_hops: [{link: sb}]}
      - {node: b, domain: amber, destination: t, hand_to: blue}
      - {node: b, domain: blue, destination: t, next_hops: [{link: qlink}]}
      - {node: t, domain: blue, destination: t, action: receive}
questions:
  controlled: {type: placement, demands: traffic, forwarding: {table: cut}}
  full-offer: {type: placement, demands: full-traffic, forwarding: {table: cut}}
```

```python
from netlab_model import ask, attach, read_model, view_digest
from ngraph import Outputs
from ngraph.frontend import run

model = read_model("replay.yaml")
print(view_digest(model) == model.results.column("model.digest").decode([0])[0])
for name, quantities in (
    ("controlled", ("offered", "admitted", "unadmitted")),
    ("full-offer", ("offered", "delivered", "dropped")),
):
    request = ask(model, name)
    study = attach(model, request, run(request, outputs=Outputs(loads=True))).studies[0]
    print(name, [study.leaf_value(quantity, 0) for quantity in quantities], study.loaded(0))
    if name == "full-offer":
        (leaf,) = study.leaves
        print(
            model.nodes.address(leaf.source),
            model.nodes.address(leaf.destination),
            study.leaf_value("dropped", 0),
        )
        rows = model.links.rows(["sb", "qlink"])
        for row, loads in zip(rows, study.loads(0, rows), strict=True):
            named = {model.nodes.address([node])[0]: amount for node, amount in loads.items()}
            print(model.links.address([row])[0], named)
```

```text
True
controlled [[8], [4], [4]] [(1, 0, 4, 4), (2, 1, 4, 10)]
full-offer [[8], [4], [4]] [(2, 1, 8, 10), (1, 0, 4, 4)]
['s'] ['t'] [4]
sb {'b': 0, 's': 8}
qlink {'b': 4, 't': 0}
```

Controlled admission admits the 4 that `qlink` holds and leaves 4 unadmitted. With admission `none`, replay sends all 8 over `sb` and drops 4 at
`qlink`. Each `loaded` entry is a link row, the node row it leaves from, its load and its capacity, the most loaded
first ([results and outcomes](results.md)).

## 16. Units

`units` states the model's units once, for the whole model. A library states none.
Each field can read a named value from `vars`, as in `units: {length: $distance-unit}`.
Reading or building the model reports `unbound-variable` at a reference with no definition.

| `units` field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `rate` | `kb/s`, `Mb/s`, `Gb/s` or `Tb/s` | `Gb/s` | every rate, capacity and `max_loss` is in it |
| `length` | `m` or `km` | `km` | every length is in it: an element's `length`, a condition's threshold, and the denominator of `capex_per_length` and `delay_per_length` |
| `time` | `s` or `ms` | `s` | every time in a model or its time answer, including propagation delay and the numerator of `delay_per_length` |
| `resolution` | `auto`, or a power of two from 2^-32 to 2^32 | `auto` | NetGraph's quantum `q`. Available capacity rounds down to whole units of `q`. A positive capacity below one unit refuses the question, including after a partial circuit cut (0.9 at `q = 1`, for example). Amounts that must fit round up. Multiply the rate by the effective demand scale and any question factor, then round up once to whole units of `q`. |
| `precision` | number above 0 and at most 0.5 | 0.001 | the precision NetGraph chooses `q` from at `auto` |

Choose a finer fixed resolution if a question is refused because a capacity is below one unit.
`auto` can help with a coarse written resolution, but chooses one quantum for the question from its prepared
inputs. It does not adapt to capacities left by individual failures. If a cut is refused at `auto`,
use a finer fixed resolution or reduce `precision` to choose a smaller quantum.

A model float means its shortest decimal spelling that reads back as the same binary64 value,
whether it comes from YAML or a mapping passed to `build_model`. Extra digits beyond binary64 do not
distinguish model values. For example, `0.144999999999999999` reads as `0.145`. An integer keeps its
integer digits. Sums and remainders are exact: a utilization bound of 0.6 holds on load 6 over capacity 10.
At `resolution: 1`, rate 0.145 at scale 100 asks for 15 units, and 0.375 at scale 3 asks for 2.
A fixed resolution names the power of two that its binary64 value equals. Both
`5.960464477539063e-08` and `0.000000059604644775390625` name 2^-24, or q = 1/16777216.
A float passed separately as a solver API amount keeps its exact binary64 value. Selectors in a
model or passed to `select` use the model number rule.

Nothing converts inside a model, and a field's name carries no unit (`length`, not `length_km`). The request keeps the exact capacity and the chosen
resolution:

```yaml
# units.yaml
units: {rate: Mb/s, length: m, resolution: 1}
physical:
  A: {}
  B: {}
  span: {ends: [A, B], length: 800}
network:
  nodes: {a: {location: A}, b: {location: B}}
  links:
    l: {ends: [a, b], capacity: 2.5, via: span}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands:
  d: {source: a, destination: b, rate: 3}
questions:
  fit: {type: placement, demands: d}
```

```python
from netlab_model import ask, read_model

model = read_model("units.yaml")
network = ask(model, "fit").network
print(
    network.units.rate,
    model.units.length.value,
    model.physical.effective("length").value.decode(model.physical.rows(["span"])),
)
print(network.units.resolution, network.capacity.from_a.value_at(0))
```

```text
Mb/s m [800]
1 5/2
```

At `resolution: 1` the capacity of 2.5 Mb/s counts as 2 whole units. A 3 Mb/s offer delivers 2 Mb/s.
Leave `resolution` at `auto` to judge closer to the stated capacity.

## 17. Refusals

A refusal has a rule, a message and any known source locations. The table covers common refusals when
reading a model or asking a question.

| Word | What it refuses | What to write |
| --- | --- | --- |
| `type` | a value of the wrong type; a plain value YAML 1.1 and 1.2 read differently | the type the field takes; `1000`, `true`, or a quoted text |
| `unquoted-date`, `null`, `merge-key`, `duplicate-key`, `invalid-yaml`, `invalid-utf8`, `invalid-tag` | a YAML form with no model value | a quoted date; leave a null key out; write each key once; plain YAML 1.2 |
| `invalid-var` | a named value that reads a variable | a literal value |
| `invalid-name` | a name with a forbidden character, a reserved name (part 2), or a key that is not text | a plain name; quote a number used as a key |
| `unknown-key` | a field the record does not declare | a declared field, or `attrs` for your own data |
| `presence` | a required field left out: a forwarding link's `capacity`, a demand's `rate`, a `required` gap, a question's `demands` | the field |
| `range` | a number or list out of its range | a value in range |
| `name-does-not-resolve` | an address one of whose steps names nothing declared | the right name; `/` to read from the root |
| `selection-finds-nothing` | a selection that selects nothing | a selection with at least one match, even for `any: all` |
| `names-two`, `wrong-kind` | two elements, or one of another kind, where one is due | one element of the right kind |
| `names-holder` | a holder at a forwarding link's, a demand's or a question's end | one of the leaves the message lists |
| `link-has-no-pair` | a link record whose ends make no pair of different nodes | two different nodes, both leaves for a forwarding link |
| `stated-twice` | one fact stated twice with two values; a definition in two files | one value, in one place |
| `held-by-two`, `end-outside-holder` | a held link inside two of its holder's links, or outside every one; a held node's place outside its holder's | a held link inside one link; a finer place inside the holder's |
| `end-outside-carrier`, `broken-chain` | a link whose ends lie outside its carrier's; segments with a gap, a branch or a ring | a carrier that holds both ends; a chain end to end |
| `not-settable`, `rule-refused` | a rule setting a defining or derived field; a form no record of that kind may write (a `count` on a rule, or a holder's written `capacity`) | the field in the record, or another form |
| `rule-refused` | an exclusion reaches a flow's own end; a computed route or support, or a reachable recorded hop, traverses an excluded element | narrow the exclusion or change the forwarding operand |
| `cycle` | rules, domains or blueprints that read or hold one another in a circle | break the circle, often by writing a value in the record |
| `unbound-variable`, `binding-not-allowed`, `binding-conflict`, `placeholder`, `invalid-binding` | a variable read where nothing binds it; a bound number used as a stored value; one variable bound twice; a variable building a name | bind it in a key or an `expand`, or define it in `vars`; write the value |
| `invalid-index`, `index-arity`, `invalid-expand`, `duplicate-member`, `count-beside-product` | a counting form whose size does not divide the count; the wrong number of indices; an `expand` with columns that do not pair; two members with one address; `count` beside a product of several columns | a form that fits the family |
| `invalid-condition` | a `match` on a field that cannot be read, or a condition of no known form | a declared field, a tag, or a derived column a selection reads |
| `invalid-holder`, `parameter-boundary` | a record holding what its kind may not; a parameter's path through a nested instance | the held record in a kind that holds it; the nested instance's own `params` |
| `routing-domain-inside` | a routing domain wholly inside another | give it a member of its own |
| `no-forwarding` | the sources have no single carrying domain, or their domain lacks a forwarding or matching mesh | give the demand one carrying scope |
| `two-meshes` | two meshes in the carrying domain select a demand | change one selection |
| `no-drain-policy` | no applicable drain policy, one that the domain's routing does not read, or the holding domains disagree | write the policy on the named domains |
| `missing-fact` | a fact needed by the question is unwritten, such as a node's `local_repair` or `switchover` | write the named fact on the named element |
| `missing-rule` | a form the language has no rule for yet: a reference under a holding key, a selection inside `segments`, a reversed range, a range with variable bounds, a negative `count`, a variable in a parameter's path, among others | the alternative the message names |
| `too-deep` | a value nested more than 100 levels | fewer levels |
| `too-large` | a build exceeds its [row limit](limits.md#rows-per-build) | a smaller population or selection, or a larger `max_rows` in the build call |
| `recursive-record` | a producer's document, given to `build_model`, that contains itself | a document without cycles (copy the shared part) |
| `not-its-end` | a key of a value by direction, or a `from`, that is not an end of the link; in a recorded table, a hop sent from an end outside the row's domain | an end of the link, or a hop sent from the row's domain |
| `ambiguous-ends` | a held wire can align with its holder in two ways and the direction matters | distinct holder sides, or a concrete sending end for a failure |
| `read-error` | a file that cannot be read | a readable path |
| `invalid-result` | a time result repeats a key, omits a requested capture or contradicts its coverage | write one reading per key and state only the covered intervals |
| `invalid-question`, `selection-kind` | `ask` given a group or something that is no question; `select` given a selection without its section key | one question address; the section key |
| `engine-refused` | an input NetGraph's own checks refuse | what NetGraph's message asks |
| `does-not-verify`, `no-router`, `no-pair`, `no-local-hop`, `closure` | a recorded table: a model digest that differs; a row at a device where its domain has no router; a wire with no routing pair; a block member with no wire; a hole or a loop in the walk; `duplicate-key`: two rows with one `(node, domain, destination)` | a table recorded on this model, whose rows follow its routers and pairs |

**Answers this release does not give** are refused by `ask`. The rule is `missing-rule` when the language
gives no rule for the answer, or `not-implemented` when the answer is not implemented.
[Known modelling limits](limits.md) lists what to write instead.

A field the language does not declare is refused at its place, whatever another tool calls it:

```yaml
# undeclared.yaml
network:
  nodes: {a: {}, b: {}}
  links:
    ab: {ends: [a, b], capacity: 10, cost: 5}
demands:
  ab: {source: a, destination: b, volume: 4}
```

```python
from netlab_model import Refused, read_model

try:
    read_model("undeclared.yaml")
except Refused as error:
    for refusal in error.refusals:
        print(refusal.rule, refusal.message)
```

```text
unknown-key link 'ab': undeclared field 'cost'
unknown-key demand 'ab': undeclared field 'volume'
```

## 19. Time questions

Use `loss_over_time` to ask what a cut, outage, failure process or maintenance plan costs while the network
reacts. It starts from the model's settled forwarding and covers `[0, horizon)`. A run converges at the start
of its final stretch without events once that stretch, within the covered period, lasts at least the
question's `quiet_time`. With the default 0, any such stretch of positive length settles the run. A
`quiet_time` at or beyond the horizon could never be met and is refused at the field. A run whose last event
at 40 s is followed by covered time to a horizon of 50 s converges at 40 s under `quiet_time: 10` and does not
converge under `quiet_time: 11`. The module binds the question
and its causes for NetLab-Sim and reads recorded [time tables](results.md#time-answers). The simulator
can return typed time tables through the
`Result(request.token, q, (TimeStudy(runs, records=captures),))` and `attach(model, request, result)` calls.
Time questions refuse demands with an exclusion (`not-implemented`).
Supply one `TimeStudy` per request study and one `TimeRunResult` per expected run, identified by its context.
The module writes each run's case, its causes, consequences and chance or count, from the planned run.
A run's `initial` fault holds only its picks. The simulator reports a fixed outage at zero as an event. The
module also includes its picks in the published source case. The records map contains captured forwarding tables by name, in the same
form as the `results` section of a results document. Use integers or `Fraction` for amounts and times that must be
exact. A float passed by a solver in a time reading keeps its exact binary64 value. Authored model
timers and offsets use the written decimal rule above.

### Time facts

All times are finite numbers in `units.time`. Timers may be zero. The horizon and each task's duration must
be positive. The timer and process fields below can be written on their elements or set by rules.

| Field | Where | When it starts or what absence means |
| --- | --- | --- |
| `detection_time` | node | From the loss of an adjacent link or neighbour until the router reports it |
| `spf_delay` | routing domain | From learning a change until the new routing table is ready. Under `bgp`, the table of its `igp`. For Open/R this is the minimum delay, doubled on another publication up to the greater of `debounce_max` and the minimum |
| `decision_delay` | routing domain | Under `bgp`: from learning a change until the new BGP table is ready and its updates are sent |
| `controller_period` | routing domain | Between two reads of the network by the controller of the meshes. 30 s if not written |
| `controller_delay` | routing domain | From such a read until the routers have the new tunnels: collecting, computing and delivering |
| `fib_update_time` | node | From a new routing table or new tunnels until the whole forwarding table is installed |
| `time_to_failure`, `time_to_repair` | node, link or physical element | Durations from the end of the process's last fault (or the start of the run), and from its next failure, respectively. Neither is needed on elements that do not run a process |

A question that needs a missing fact is refused with its element or domain. A short failure that ends before
detection is not reported. A new change joins an already waiting SPF calculation or FIB installation without
restarting its timer. The first new table from any routing source starts the installation. A port change alone does
not. A table from another source joins it. Local repair removes an installed member at the router's own detection. A drop itself
is invisible to routing: only a [health policy](#health-policies) reacts to it. A hard drain withdraws its sending
directions at once.

### Tunnels in time

A time question can use the `centralized_te` meshes of one domain. A controller places their LSPs as strict paths and
places them again as the network changes. Write the domain's own `forwarding` too: the demands no mesh takes use it,
and the meshes rely on it. Use `shortest_paths`, `open_r` or `bgp` on the domain. With Open/R, including
`igp: open_r` under BGP, both loopbacks follow the same IGP. The controller reads the published adjacencies
and the higher cost of each pair of directions, including soft drains. It combines the newest whole publication
per router from all enabled routers, even across a partition. A change still awaiting publication can miss a read.
Sim has no Open/R TTL timer, so a stopped router’s last publication can survive in a peer’s database until replaced or lost.
`ask` checks the routing modes of the selected scopes before requiring controller and detection times.

```yaml
# tunnels-in-time.yaml
units: {time: ms, resolution: 1}
network:
  nodes: {R: {asn: 65000}, E1: {asn: 65000}, E2: {asn: 65000}, X: {asn: 65100}}
  links:
    R-E1: {ends: [R, E1], capacity: 100, metric: 10}
    R-E2: {ends: [R, E2], capacity: 100, metric: 20}
    E1-E2: {ends: [E1, E2], capacity: 100, metric: 5}
    E1-X: {ends: [E1, X], capacity: 100}
    E2-X: {ends: [E2, X], capacity: 100}
rules:
  - {nodes: '**', set: {detection_time: 20, fib_update_time: 50, local_repair: true, switchover: false}}
  - {links: '**', set: {delay: 1}}
domains:
  wan:
    nodes: '**'
    spf_delay: 10
    decision_delay: 10
    controller_delay: 1000
    forwarding: {routing: bgp, igp: shortest_paths, admission: none}
    meshes:
      gold: {demands: {match: {attrs.class: gold}}, count: 2, routing: centralized_te, admission: none}
demands:
  gold: {source: R, destination: X, rate: 40, attrs: {class: gold}}
  rest: {source: R, destination: X, rate: 10}
failures: {cut: {links: R-E1, effect: down}}
questions:
  worst: {type: loss_over_time, demands: '**', failures: cut, horizon: 60000}
  middle: {type: loss_over_time, demands: '**', failures: cut, horizon: 60000, controller_phase: mean}
```

```python
from netlab_model import ask, read_model

model = read_model("tunnels-in-time.yaml")
for question in ("worst", "middle"):
    controller = ask(model, question).controller
    print(question, controller.period, controller.delay, controller.phase, controller.mode)
```

```text
worst 30000 1000 30000 worst
middle 30000 1000 15000 mean
```

**Which tunnels a flow takes.** A router first finds the route, then the demand's mesh picks the LSPs to the end that
the route names. Under `bgp` that end is the router where the traffic leaves the AS, so a mesh has LSPs between every
two routers of an AS that have an eBGP session or are an end of one of its demands. The routes of meshed demands name
a second loopback of that router, and BGP follows both loopbacks through the IGP, not through the LSPs. Under
`shortest_paths` the ends are those of the demand. A flow never moves to another mesh or to the domain's own
forwarding because its LSPs failed.

**When tunnels change.** The controller reads the links and metrics that the IGP knows, and the traffic each head
sends into each mesh toward each tail. After `controller_delay` the routers have the new LSPs, and each replaces its
groups at once when its `fib_update_time` ends. The next read is a period after the previous one. Between reads a
failure further along an LSP loses the share of that LSP. A head repairs a failed link of its own as `local_repair`
says.

**Where the failure falls in the cycle.** `controller_phase` sets the time from zero to the first read:

| Written | First read | A failure at zero waits for a read |
| --- | --- | --- |
| `worst`, or nothing | a whole period after zero | the longest: it has just missed a read |
| `mean` | half a period after zero | the average, if it is equally likely at any moment of the cycle |
| a time | then | that time |

A word keeps its meaning when `controller_period` changes. The words describe the wait of a failure at zero, not that
of a later one. A read that comes before the IGP knows of the failure does not help, so a phase shorter than that time
can lose slightly more than `worst`. The run's `controller` record states the phase used and, as `mode`, how it was chosen: `worst`, `mean`
or `given` for a number, even one equal to the period. In the example a cut further along a gold LSP would last
30 000 + 1000 + 50 ms by default and 15 000 ms less in `middle`.

`mean` gives the loss at the average wait. The average loss over all phases is the same only if the loss grows linearly
with the wait. To get that average, ask with phases spread evenly over the period and average the answers. Write
`controller_phase: $phase` and bind each value with `with_vars`. A question cannot list several phases itself.

**Work on a router that carries LSPs.** A drain moves an LSP only at the controller's next read, so a phase
`{after: N, effect: down}` can cut LSPs that have not left yet. Their traffic is lost until the controller replaces them.
Over Open/R nothing is lost if

`N >= adjacency_delay + controller_period + controller_delay + fib_update_time`,

counting the largest `fib_update_time` of the heads, and once more if an LSP is longer than six links. The rule needs a
way round with enough capacity that costs less than the drained one. It is about traffic through the router: what
starts or ends there does not leave.

Here `R` sends 40 through `P1`, which is drained at 0 and down after `wait` seconds. The way round is `P2`:

```yaml
# drain-tunnels.yaml
units: {rate: Gb/s, time: s, resolution: 1}
vars: {wait: 10, phase: worst}
network:
  nodes: {R: {}, P1: {}, P2: {}, E: {}}
  links:
    R-P1: {ends: [R, P1], capacity: 100, metric: 10}
    P1-E: {ends: [P1, E], capacity: 100, metric: 10}
    R-P2: {ends: [R, P2], capacity: 100, metric: 15}
    P2-E: {ends: [P2, E], capacity: 100, metric: 15}
rules:
  - {nodes: '**', set: {detection_time: 0.02, fib_update_time: 0.05, local_repair: true, switchover: false}}
  - {links: '**', set: {delay: 0.001}}
domains:
  wan:
    nodes: '**'
    spf_delay: 0.01
    controller_period: 30
    controller_delay: 1
    forwarding: {routing: open_r, admission: none}
    drain: {soft: {metric: 1000}}
    meshes:
      gold: {demands: gold, count: 1, routing: centralized_te, admission: none}
demands:
  gold: {source: R, destination: E, rate: 40}
maintenance:
  upgrade: {select: {nodes: P1}, duration: 300, phases: [{drain: soft}, {after: $wait, effect: down}]}
questions:
  loss: {type: loss_over_time, demands: gold, horizon: 600, maintenance: [upgrade], controller_phase: $phase}
```

```python
from netlab_model import ask, attach, read_model
from netlab_sim.frontend import run
from ngraph.frontend import place_tunnels

model = read_model("drain-tunnels.yaml")
for wait, phase in ((10, "worst"), (10, 0.9), (32.05, 0.9)):
    request = ask(model.with_vars({"wait": wait, "phase": phase}), "loss")
    result = run(request, controller=lambda read: place_tunnels(request, read.topology, read.offers))
    (study,) = attach(request.model, request, result).studies
    print(wait, phase, study.value("lost", 0))
```

```text
10 worst 842
10 0.9 878
32.05 0.9 0
```

The first read, at 30, puts the new LSPs in place at 30 + 1 + 0.05 = 31.05, and 40 × (31.05 − 10) = 842 Gb are lost.
`worst` is not the worst here. `P1` publishes its drain only at 1, after `adjacency_delay`. A read at 0.9 misses it, the
next one comes at 30.9 and 40 × (31.95 − 10) = 878 are lost. The rule covers every phase: 1 + 30 + 1 + 0.05 = 32.05.

A [`gate`](#maintenance-in-time) does not replace the rule. It places the LSPs anew for each state of the work, as if
the controller had already finished. With `max_loss: 0` it holds back work without a way round, but not work with a
short `N`: it sees neither the LSPs still on the router nor a controller that is late or misses the drain. Ask it about
the demands of the meshes and those that Open/R carries in separate questions.

NetLab-Sim runs meshes with `admission: none` whose heads write `switchover: false`. Maintenance with meshes
uses Open/R and numeric soft drains. Under BGP the IGP must be `open_r`.

### Faults and random draws

`failures` applies each initial case at zero and holds it through the horizon. Each named set or policy is a
separate study. An `outages` row names one failure set under `failures`, with `start` and optionally `end`
(default the horizon). [Failures by value](#failures-that-follow-a-value) have more forms. The set must have one static outcome. For example, `any: 2` and `any: all` both
qualify on a pool of two elements. The outage has the set's effect and requires `0 <= start < end`.
To drop elements in a time question, name the concrete nodes, links or physical records instead of a failure domain.

`notice` says that people [know of the outage beforehand](#announced-outages).

`random_failures` selects whole elements by kind, for example `{links: '**', match: {attrs.kind: long}}`. Each
selected element runs its own process. It starts healthy, alternates time to failure and repair, and fails
`down`. Other active causes do not move its clock. A physical fault removes only circuits that use the
failed carrier. At each change, combine the active causes before resolving their consequences. Down takes
precedence over drop, and hard drain over soft drain.

Write each process time as `{mean: T}` with an optional `distribution`. The mean is arithmetic. It is
positive for time to failure and nonnegative for time to repair. On a physical element the time to failure can be
[a rate](#failure-rates-and-availability) instead. An element whose rate gives no failures has no process.

| Distribution | Parameter | Reading |
| --- | --- | --- |
| `exponential` (default) | none | Constant failure rate of `1 / mean` for a positive mean |
| `constant` | none | Always the stated mean |
| `weibull` | positive `shape` | Scale is mean divided by Γ(1 + 1/shape). Shape 1 has the same draw as exponential |
| `lognormal` | positive `sigma` | Standard deviation of the logarithm. Its mean on the log scale is ln(mean) − sigma²/2 |

Give `shape` or `sigma` only with its distribution. Constant durations and zero-duration repairs consume no
random draw. Each other duration consumes one uniform draw. A zero-duration repair produces an empty fault
interval, leaving the network unchanged.

A process with a positive constant duration adds each constant as the exact authored number and each sampled
duration as the exact value of its binary64 draw. Other processes accumulate their times in binary64. For
each required step, the process adds the binary64 projections of the current time and duration. The sum must
be finite, and a positive duration must advance the projected time. An exact endpoint must also convert to a
finite binary64 value.

Faults start strictly before the horizon. A repair that reaches or passes the horizon keeps its full duration
and ends the process for that run.

With processes, write `seed` and `iterations` together. In each occurrence, every concrete element has one stream
for its times to failure and another for its times to repair. Adding another selected element cannot change an
existing element's draws. Another repair law keeps the same draws of the time to failure: an element works as long
before its n-th failure, and only the repairs in between differ. Repeated initial cases still get separate runs. An undrawn healthy control has no process faults and counts zero.
Without processes, cases retain their exact chance or draw count. Time studies do not combine cases merely
because their initial effective rows match. Different authored causes keep their own events.
Fixed outages and the plan apply in every run.

### Maintenance in time

Each task of a plan used in time needs a `duration`, longer than the `after` of its last phase. A question that names a list of plans executes them together
starting at zero, constrained by the domains' `max_unavailable` and the plans' `windows` and `gate`. A window is
`{start, end, period}` with `0 <= start < end`. The whole task must fit. With a `period` the window opens again
after each one, for example `{start: 0, end: 3600, period: 86400}` for one hour a day. When no windows are stated a
task may start any time before the horizon.

`gate` is a list. Each name is a group of static placement questions or a [health policy](#health-policies), and a
name that is both is refused. All of them must hold for a task to start. A policy in a gate is a bound on the groups
the task takes a member of, alone or together with the tasks under way: they must be healthy at once, whatever the policy's `for`. Give each question of a gate
an effective bound.
A `max_loss`, `max_loss_ratio`, `max_excused` or `max_delay` list in a gate question needs at least one limit. Reading or building the model
rejects an empty list at that field (`invalid-question`), even if no time question uses the plan.
`require` is a condition of the plan itself, with `min_up` and `min_passing` as in a [health policy](#health-policies):
before a task starts, the element it takes must meet it. `require: {min_up: 100%}` starts no work on an element that is
down. `max_parallel` is how many tasks of the plan may be under way at once.

A task waits for the actual end of other work. The planned end is not used to admit it earlier, since the work may be
interrupted and end otherwise.

A limit of zero is valid, for example `max_loss: [{demands: gold, limit: 0}]`. Add `max_excused` when the work must not
go on while an end of the traffic is down: such traffic is not offered, so `max_loss` does not see it.
The gate sees the candidate drain
together with all already active causes. If a running task's policy breaks, the task finishes, but no new task
starts while it is broken.

Each gate member is asked on the run's state: its drains, and its active causes. The member's own failures are
added to those causes and resolved together with them, as at any change in the run, not merged with the
state's rows afterwards. A member therefore writes no `maintenance`, no `forwarding.from` and no `scale` from
another question, since each would give it a state or an answer besides the run's. The time question is refused
with the gate and the member that writes one.

On a run's state a member's cases are numbered by their authored causes. Case 0 has no cause of its own and reads
the state alone. Each further set of causes follows in order of first appearance, as for a time study. Two
cases are never combined because their rows match, since the state's causes can resolve them differently. For
example, a link `l3` rides one segment with two rails, and
`one-rail: {physical: ['path-a/rail[1]', 'path-a/rail[2]'], any: 1}` takes either rail. Asked alone, both outcomes leave `l3` up and form one case. On a
state where rail 2 is already down, the member has three cases: 0 (the state, chance 0), 1 (rail 1, chance
1/2, `l3` down) and 2 (rail 2, chance 1/2, `l3` up).

Give an `order` such as `[attrs.rank]` or `[name]`, by address, where tasks compete. Two tasks, or a task and a group of a health policy,
compete when both are ready at the same instant and only one may start. Their ranks must then be present, distinct
and comparable, and are tried in rising order. The model does not check ranks beforehand: `rank` holds `None` for a
field an element does not state, and a run in which nothing decides between two of them stops as disputed. A plan's
position in the list sets no priority. A hard drain wins over a soft one on the same element.

Two routers are upgraded one at a time, in a nightly window of an hour. Each is drained for 10 minutes, reloads for
20 and stays drained for 5 more. A start needs the pair to keep one router up through all of it:

```yaml
# works.yaml
units: {time: s, resolution: 1}
network:
  nodes:
    A: {detection_time: 0}
    R1: {detection_time: 0, attrs: {turn: 1}}
    R2: {detection_time: 0, attrs: {turn: 2}}
    B: {detection_time: 0}
  links:
    a1: {ends: [A, R1], capacity: 10}
    b1: {ends: [R1, B], capacity: 10}
    a2: {ends: [A, R2], capacity: 10}
    b2: {ends: [R2, B], capacity: 10}
domains:
  net:
    nodes: '**'
    forwarding: {routing: shortest_paths, admission: none}
    drain: {soft: {metric: 100}}
  pair: {nodes: [R1, R2], max_unavailable: {nodes: 50%, counts: [maintenance, failures]}}
health:
  pair: {domains: pair, require: {min_up: [{nodes: '*', limit: 1}]}, counts: [failures, maintenance]}
maintenance:
  os:
    select: {nodes: [R1, R2]}
    order: [attrs.turn]
    duration: 2100
    phases: [{drain: soft}, {after: 600, effect: down}, {after: 1800, drain: soft}]
    windows: [{start: 0, end: 3600, period: 86400}]
    gate: [pair]
failures:
  r2: {nodes: R2}
demands:
  d: {source: A, destination: B, rate: 8}
questions:
  q: {type: loss_over_time, demands: d, horizon: 172800, maintenance: [os], finish_by: 90000,
      outages: [{failures: r2, start: 90000, end: 90600}]}
  each-state: {type: placement, demands: d, maintenance: [os]}
```

```python
from netlab_model import TimeCaseResolver, ask, read_model

model = read_model("works.yaml")
time = ask(model, "q").time
assert time is not None
resolver = TimeCaseResolver(model)
(plan,) = time.maintenance
print(time.limits, plan.windows, plan.gate_policies)
first, second = plan.tasks
for number, phase in enumerate(first.phases):
    state = resolver.resolve((), tasks=[(first, number)])
    print(
        phase.after, model.nodes.address(state.failures.nodes), model.nodes.address(state.drains.soft.nodes)
    )
print("deadline:", time.finish_by)
print("two at once:", resolver.usage((), [(first, 0), (second, 0)]))
print("R2 is down:", resolver.broken(time.outages, [(first, 1)]))
print("static:", [task[2:] for state in ask(model, "each-state").states for task in state.tasks])
```

```text
(Limit(domain='pair', kind='nodes', count=1),) (Window(start=0, end=3600, period=86400),) (0,)
0 [] ['R1']
600 ['R1'] []
1800 [] ['R1']
deadline: 90000
two at once: (2,)
R2 is down: ((Breach(bound='min_up', index=0, value=0, limit=1),),)
static: [('R1', 'soft'), ('R1', 'down'), ('R2', 'soft'), ('R2', 'down')]
```

The first night has room for one router: 2,100 s of work do not fit into the 1,500 s that remain. The second starts at
86,400 and is over at 88,500, before the deadline. `finish_by` does not change what a run does. It asks the answer in
what share of runs every task was over by then, and in how many a task was not over at the horizon
([reading](results.md#time-answers)). It must not exceed the horizon. A question that has only `campaigns` takes it
too: each campaign must then have finished by the deadline, or be displaced at the end.

Use `maintenance: {upgrade: {any: 1}}` to ask about each task alone. It starts at zero and stops at its duration,
without reading its record's order, windows or gate, and without limits. Other values of `any` are refused.

### Announced outages

A provider writes that it will cut a link from 5 to 9. `notice: 3` on the outage says that its start and its end are known
3 before the start, here from 2 on, or from 0 if the start is nearer than that. A gate then sees the outage coming:

| Written | What a gate knows |
| --- | --- |
| no `notice` | the outage once it has started, as any failure, and never when it ends |
| `notice: 0` | both times, from the start of the outage |
| `notice: 3` | both times, from 3 before the start |
| `notice` without `end`, or with an `end` at the horizon or later | the start as above, and no repair within the run |

Before a task takes anything down, the gate is asked about every state from now until the work and what follows from it are
over, with the announced starts and ends in their places. It is asked only about states that the work changes. While the element
would be down without the work too, there is no question. Once an announced end would bring the element up and the work
still keeps it down, there is one. A notice does not take the outage back, does not move it, and does not make a task
return that is being drained already.

`notice` belongs to outages at fixed times. An outage whose elements [follow a value](#failures-that-follow-a-value) refuses
it, and random failures come unannounced.

Here link `x` needs 7 s of work, and its neighbour `y` will be cut on [5, 9). From 7 on the demand is 9:

```yaml
# notice.yaml
units: {time: s, resolution: 1}
vars: {lead: 3}
network:
  nodes: {S: {detection_time: 0, fib_update_time: 0}, T: {detection_time: 0, fib_update_time: 0}}
  links:
    x: {ends: [S, T], capacity: 10, metric: 1}
    y: {ends: [S, T], capacity: 10, metric: 2}
    z: {ends: [S, T], capacity: 6, metric: 3}
domains:
  net: {nodes: '**', spf_delay: 0, forwarding: {routing: shortest_paths, admission: none}}
maintenance:
  service: {select: {links: x}, duration: 7, windows: [{start: 3, end: 17}], phases: [{effect: down}], gate: [safe]}
failures:
  cut: {links: y}
demands:
  d: {source: S, destination: T, rate: 1, scale: {values: [6, 9, 9], every: 7}}
questions:
  safe: {questions: {capacity: {type: placement, demands: d, max_loss: 0}}}
  q: {type: loss_over_time, demands: d, horizon: 17, maintenance: [service],
      outages: [{failures: cut, start: 5, end: 9, notice: $lead}]}
```

```python
from netlab_model import ask, read_model

model = read_model("notice.yaml")
for lead in (3, 0, 10):
    time = ask(model.with_vars({"lead": lead}), "q").time
    assert time is not None
    (cut,) = time.outages
    print(lead, cut.start, cut.end, cut.known_from)
```

```text
3 5 9 2
0 5 9 5
10 5 9 0
```

Work from 3 to 10 would leave only `z` with its 6 from 7 to 9. With `notice: 3` the gate sees this at 3 and holds the
work until `y` is back. With `notice: 0` nobody knows of the cut at 3. The work starts, and (9 − 6) × 2 = 6 are lost.

### Health policies

A policy under `health` says what must be up or pass traffic in each group it selects, and what automation does when
it is not. Every time question reads all policies of the model.

| Field | Value | Unwritten |
| --- | --- | --- |
| `nodes`, `links` or `domains`, with `match` | the groups: each selected element is one | refused |
| `require` | `min_up`, `min_passing` or both | refused |
| `for` | time a group stays broken before automation acts | 0 |
| `phases` | drains, as for maintenance: a list of `{after, drain}` | unhealthy time is only reported |
| `hold` | time a group stays healthy before its drain ends | 0 |
| `counts` | a list of `failures` and `maintenance`: whose work breaks the bounds | both |
| `respect_limits` | domains whose `max_unavailable` a drain waits for | waits for none |
| `order` | a list of field paths, or `name`, as for maintenance | groups that compete stop the run as disputed |

`min_up` counts elements that are not down. `min_passing` counts those that are neither down nor drop traffic, as a
perfect probe between the ends would see. Consequences count: a cut cable takes down the links it carries. A drain
breaks neither bound, so automation never reacts to a drain, its own included.

A bound is a whole number or a share, which rounds up: 75% of 6 needs 5. It counts the group's own element, or for a
domain the leaf nodes, forwarding links and physical elements it contains. To count other elements, write a list such
as `min_up: [{links: '*', limit: 100%}]`. Each item selects inside the group: in a link, the links it holds; at a
node, the links that end at it; in a domain, what it contains. Where a selection takes a holder and something it
holds, only what is held counts. A holder is up while any leaf in it is up. A bound that needs more than its
selection has is refused.

`respect_limits` waits only for the domains it names. A policy without it drains at once, and the drain still uses
the limits that count `health`, so new work waits.

The next network has a bundle of two lines and a router that can drop traffic silently. One line of the bundle is not
enough, so automation moves traffic off the bundle after 5 s:

```yaml
# health.yaml
units: {time: s, resolution: 1}
network:
  nodes:
    A: {detection_time: 0}
    B: {detection_time: 0}
    M: {detection_time: 0, attrs: {turn: 1}}
  links:
    ab: {ends: [A, B], links: {line: {count: 2, ends: [A, B], capacity: 10}}}
    am: {ends: [A, M], capacity: 20}
    mb: {ends: [M, B], capacity: 20}
domains:
  net:
    nodes: '**'
    forwarding: {routing: shortest_paths, admission: none}
    drain: {soft: {metric: 100}, hard: exclude}
    max_unavailable: {nodes: 1}
health:
  lag: {links: ab, require: {min_up: [{links: '*', limit: 100%}]}, for: 5, phases: [{drain: soft}]}
  silent: {nodes: M, require: {min_passing: 100%}, for: 30, hold: 60, respect_limits: net, order: [attrs.turn],
           phases: [{drain: soft}, {after: 270, drain: hard}]}
failures:
  cut: {links: 'ab/line[1]'}
  dark: {nodes: M, effect: drop}
demands:
  d: {source: A, destination: B, rate: 15}
questions:
  q: {type: loss_over_time, demands: d, horizon: 60,
      outages: [{failures: cut, start: 1, end: 10}, {failures: dark, start: 20}]}
```

```python
from netlab_model import TimeCaseResolver, ask, read_model

model = read_model("health.yaml")
time = ask(model, "q").time
assert time is not None
resolver = TimeCaseResolver(model)
cut, dark = time.outages
for faults in ((cut,), (dark,)):
    for group, breaches in zip(time.groups, resolver.broken(faults)):
        for breach in breaches:
            print(group.identity, breach.bound, f"{breach.value} of {breach.limit}")
state = resolver.resolve((cut,), drains=[(time.groups[0], 0)])
print("down", model.links.address(state.failures.links))
print("drained", model.links.address(state.drains.soft.links))
```

```text
('lag', 'links', 'ab') min_up 1 of 2
('silent', 'nodes', 'M') min_passing 0 of 1
down ['ab/line[1]']
drained ['ab/line[1]', 'ab/line[2]']
```

### Campaigns

A campaign takes a value, such as a software version, to a set of elements in stages. It says what the elements should
have. Plans of maintenance do the work, and an element has the new value when its job ends. Until then it has the old
one.

| Field | Value | Unwritten |
| --- | --- | --- |
| `select` | a selection of nodes, links, physical elements or domains | refused |
| `set` | a map of fields to values: attributes, such as `{attrs.version: 42}`, and the [`capacity`](#capacity-in-a-campaign) of links | refused |
| `start` | when the first stage begins | refused |
| `stages` | a list of stages, below | refused |
| `healthy` | names of [health policies](#health-policies) that judge the elements with the new values | the campaign is never sick |
| `done` | the share of a stage that must have the values and be healthy | 100% |
| `hold` | for how long without a break it must be so before the next stage | 0 |
| `via` | the plans of maintenance that do the work. Exactly one must cover each element | refused, unless each stage states it |
| `rollback` | `{after, via}`: after being sick for `after`, the campaign is closed and its elements go back | a sick campaign stands |

| Field of a stage | Value | Unwritten |
| --- | --- | --- |
| `select`, `first` or `any` | write one: named elements, the first ones by `order`, or random ones. `first` and `any` take a number or a share, rounded up | refused |
| `order` | with `first`: a list of field paths, or `name` for the address, that tell all elements apart | refused with `first` |
| `per` | with `first` or `any`: a field. Each group of equal values gets the number or the share | all elements are one group |
| `weight_by` | with `any`: a field with a number of 0 or more. An element of weight 0 is not picked | equal weights |
| `done`, `hold`, `via`, `rollback` | as for the campaign | those of the campaign |

**What reads the values of the moment.** The network has the [capacities](#capacity-in-a-campaign) of the moment. The
`match` of a failure set, at any depth of its selection, reads values of the moment too:

| Failure set in | Its `match` reads |
| --- | --- |
| `outages` | every field that the campaigns set, [at each moment](#failures-that-follow-a-value) |
| a question of a `gate` | the capacities when the gate asks |

A gate asks about the network of the moment, and it does not know what attributes the elements have by then. So a run is
refused if a question of its gates has a failure set that would take other elements once a campaign of the run changes
an attribute. Only elements that the selection can reach count: `domains: west` with `match: {nodes.attrs.version: 40}`
reads the nodes in `west`, and a campaign on other nodes does not matter. But if one of the nodes in `west` changes its
version, the run is refused even if `west` would be taken either way. The same holds if `demands` of such a question, or
of its bounds, reads a field that these campaigns change on the demands it selects or on their ends. Select by name
there, or by a field that stays.

Every other selection is made once, with the values at the start, and keeps its elements for the whole run: `select` of
campaigns, stages and plans, the members of domains and so what `max_unavailable` counts, the groups of health policies
and what `min_up` and `min_passing` count in them and in `require`, `random_failures`, and `failures` of the time
question itself. `order`, `per` and `weight_by` read the start too.

**Stages.** A stage includes the stages before it and adds elements up to its own size. If they already have more, it
adds none, but its `hold` counts anew. The next stage begins once `done` of all elements up to here have had the values
and been healthy for `hold`. With `hold: 0` several stages can begin at one instant. Which elements a stage has does not
depend on how the work goes. `any` is drawn once in each run, so each run has other elements, and the question needs
`iterations` and `seed`. Work takes the elements of `first` in its `order`, those of `any` as drawn, and those of
`select` by the `order` of the plan. Without one that decides, the run stops as disputed.

**Sick.** An element is unhealthy if it has the values and a group of a policy in `healthy` with this element is broken.
The campaign is sick when the unhealthy ones are more than `1 - done` of its stages so far. It then starts no jobs.
Planned work never makes it sick. It is judged after its last stage too. An element that a later campaign took over
while unhealthy still counts as unhealthy for the earlier one.

**Several campaigns.** An element should have the value of the campaign with the latest `start` among those that have
reached it and are not closed. Two campaigns cannot set different values of one field on one element from the same
`start`. A later campaign that takes all elements of an earlier one displaces it, and the earlier one opens no more
stages. If the later one is closed, the earlier one counts its `hold` anew. One job installs everything due on the element,
if the campaigns name the same plan for it. Without an `order` that says otherwise, work for an earlier campaign goes first.

**Work.** What a job installs is fixed when it starts, and it is finished even if the campaign becomes sick. A failure of the
element ends the job, the old value stays and the element waits again. An element that is down already takes no second
place in `max_unavailable`, and a `gate` is not asked about work on an element while failures keep it down or dropping
traffic. Nobody knows when a repair will end unless the outage was [announced](#announced-outages). So the gate does not
object if work keeps the element down for longer than the repair would. For example, each of two routers can carry all
12 Gb/s, and the gate allows no loss. The first is down until second 2, and work on it from second 0 keeps it down until
second 10. The second fails for good at second 1. With the work 108 Gb are lost, without it 12. In a gate and in
`require`, `min_up` does not count a [failure by value](#failures-that-follow-a-value) if a job that replaces the value
waits and its campaign may start it.

**Going back.** Being sick for `after` closes a campaign for good, whichever elements are unhealthy in the meantime. Make
`after` longer than an ordinary repair. On each element that has its value, or is getting it:

1. If a later campaign has reached the element and is neither sick nor displaced, the element does not go back. The job
   of the later campaign comes next, even if a window, a gate or a limit holds it.
2. Otherwise the plan of `rollback` restores the last value the element had whose campaign is not closed, or the one from the
   start. If the later campaign recovers while the job waits, the job is withdrawn. A job under way is finished.
3. An earlier campaign whose value the element never had installs it afterwards in its usual way, as a second job.
4. A restored value belongs again to the campaign that installed it. A value whose installation was interrupted was never
   there.

So an element can go back to the value of a campaign that is sick but not closed. Without `via`, `rollback` uses the plans
that installed the values.

#### Capacity in a campaign

`set: {capacity: 20}` replaces the capacity of links, for example when faster ports go in. The value is one number above
zero, the capacity of the whole link in each direction, and a link must have one number above zero before it too. A link
that already has it needs no work. A link that holds links has their sum, so select the links in it: `bun/*` instead of
`bun`.

The value is what is installed. Lost circuits do not change it, only what the link can carry: a link that went from 10
to 20 and has lost half of its circuits carries 10. A failure set with `match: {capacity: 20}` follows the installed
value, and `weight_by: capacity` reads the capacities at the start of the run. The set draws from the links in a bundle
under `**`. One that names the bundle itself is refused in `outages`, since its sum changes.

A gate question sees the installed capacities in its network and in what its failure sets match: with `x` at 20
instead of 10, `match: {capacity: 20}` takes `x` too, and a bundle that holds `x` has the new sum. Weights are those at
the start here too. A gate question that matches [an attribute that the campaigns change](#campaigns) is refused.

Two links of 10 carry a demand of 12. They get 20 one after another, and each is down for 4 seconds:

```yaml
# faster.yaml
units: {time: s, resolution: 1}
network:
  nodes: {a: {}, b: {}}
  links:
    x: {ends: [a, b], capacity: 10}
    y: {ends: [a, b], capacity: 10}
rules:
  - {nodes: '**', set: {detection_time: 0}}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths, admission: none}}
demands:
  d: {source: a, destination: b, rate: 12}
maintenance:
  swap: {duration: 4, phases: [{effect: down}], max_parallel: 1}
campaigns:
  up: {select: {links: [x, y]}, set: {capacity: 20}, start: 0, stages: [{first: 100%, order: [name]}], via: [swap]}
questions:
  loss: {type: loss_over_time, demands: d, horizon: 60, campaigns: [up]}
  fit: {type: placement, demands: d}
```

```python
from netlab_model import TimeCaseResolver, ask, read_model

model = read_model("faster.yaml")
time = ask(model, "loss").time
print(time.fields[0].name, time.fields[0].values)
resolver = TimeCaseResolver(model)
first, second = time.maintenance[0].tasks
for state in (
    resolver.resolve((), tasks=[(first, 0)]),
    resolver.resolve((), tasks=[(second, 0)], capacities=[(time.targets[first.target].row, 20)]),
):
    capacity = ask(model, "fit", base=state).network.capacity.from_a
    print("down", state.failures.links, "capacity", [capacity.value_at(i) for i in range(2)])
```

```text
capacity (10, 20)
down (0,) capacity [10, 10]
down (1,) capacity [20, 10]
```

While `x` is down, `y` carries 10 of the 12, and 2 are lost for 4 seconds: 8 Gb. While `y` is down, `x` has 20 already and
nothing is lost.

#### Failures that follow a value

A failure set whose `match` reads a field that the campaigns set follows the value: `match: {attrs.version: 42}` fails
elements only while they have version 42. Its item in `outages` says when:

| Written | An element with the value fails |
| --- | --- |
| `while: matches` | from the installation until the value changes |
| `while: matches, after: {mean: 3600}` | that long after the installation, until the value changes |
| `after: {mean: 3600}, time_to_repair: {mean: 600}` | that long after the installation, for the time of the repair |
| `while: matches, start: 7200` | from this instant, or from the installation if that is later, until the value changes |
| `start: 7200, end: 9000` | in this interval if it has the value at 7200 |

A set without `any` or `probability` is refused if more than one element can match in the run. An element can match if
the campaigns that take it can give it all the values that the set reads at the same moment, in an order that they
allow:

- Campaigns open in the order of `start`, and one that starts at the horizon or later gives nothing. Any job and any
  stage after the first can come late.
- One job sets everything that its plan has to set on the element then, also for several campaigns. So if a campaign
  takes a link from 10 Gb/s and version 1 to 20 Gb/s and version 2, the link never has 20 Gb/s with version 1. If two
  campaigns with different plans do it, it can.
- A campaign with `rollback` can close, and the element gets the values from before it. Work of a campaign with
  `healthy` can stand still while it is sick.

This looks at one element at a time. It does not weigh how long work takes or how other elements do, so an element can
count although no run gets that far. `any: k` can then pick it, and in such a run it does not fail.

`after` and `time_to_repair` are laws as for [random failures](#faults-and-random-draws). A repaired element does not fail again until
a value is installed on it again. Each installation of a value that matches starts `after` anew, also on an element
under repair. If this time runs out during the repair, no separate failure follows, since the element is down already.

Whether a mode of a policy applies is drawn once in each run for each policy and value. Which elements it takes and how
long `after` lasts are drawn for each element too. The draws do not depend on the plan or on other elements, so two plans
with the same seed face the same bad releases. Two policies that name one failure set draw it apart, and so does a mode
that names it twice. A failure belongs to the element and the value, not to an
attempt: an element that a version kills is killed again when the version is installed again.

Here a release comes every week. It starts with one random leaf in each hall. One release in twenty is bad, and then it
kills four leaves in ten:

```yaml
# releases.yaml
units: {time: s, resolution: 1}
network:
  nodes:
    leaf:
      nodes:
        a1: {attrs: {hall: a}}
        a2: {attrs: {hall: a}}
        a3: {attrs: {hall: a}}
        b1: {attrs: {hall: b}}
        b2: {attrs: {hall: b}}
    spine: {}
  links:
    up: {ends: ['leaf/*', spine], capacity: 10}
rules:
  - {nodes: '**', set: {detection_time: 1, fib_update_time: 0}}
  - {nodes: 'leaf/*', set: {attrs.version: 40}}
domains:
  net:
    nodes: '**'
    forwarding: {routing: shortest_paths, admission: none}
    spf_delay: 0
    drain: {soft: {metric: 100}}
  leaves: {nodes: 'leaf/*', max_unavailable: {nodes: 1}}
health:
  leaf: {nodes: 'leaf/*', require: {min_up: 100%}, counts: [failures]}
campaigns:
  sw:
    expand: {mode: zip, vars: [{v: [41, 42]}, {at: [0, 604800]}]}
    select: {nodes: 'leaf/*'}
    set: {attrs.version: $v}
    start: $at
    stages:
      - {any: 1, per: attrs.hall, hold: 259200}
      - {first: 60%, order: [name]}
      - {first: 100%, order: [name]}
    healthy: [leaf]
    hold: 86400
    via: [reload]
    rollback: {after: 3600, via: [urgent]}
maintenance:
  reload:
    duration: 3600
    phases: [{drain: soft}, {after: 600, effect: down}, {after: 2400, drain: soft}]
    require: {min_up: 100%}
    windows: [{start: 0, end: 14400, period: 86400}]
  urgent: {duration: 3600, phases: [{drain: soft}, {after: 600, effect: down}], max_parallel: 5}
failures:
  bad:
    expand: {vars: [{v: [41, 42]}]}
    modes:
      - {weight: 95, failures: []}
      - {weight: 5, failures: [{nodes: 'leaf/*', match: {attrs.version: $v}, probability: 0.4}]}
demands:
  d: {source: leaf/a1, destination: leaf/b1, rate: 8}
questions:
  risk: {type: loss_over_time, demands: d, horizon: 1209600, iterations: 100, seed: 7, campaigns: [sw],
         outages: [{failures: bad, while: matches, after: {mean: 3600}}]}
```

```python
from netlab_model import ask, read_model

request = ask(read_model("releases.yaml"), "risk")
time = request.time
assert time is not None
print(time.fields[0].name, time.fields[0].values)
for campaign, stages in zip(time.campaigns, request.run_stages(0, 1)):
    print(campaign.start, [[time.targets[i].name for i in stage] for stage in stages])
bad = {run: request.run_value_faults(0, run) for run in range(1, 101)}
print("bad in runs", [run for run, faults in bad.items() if faults])
for fault in bad[18]:
    print(time.targets[fault.target].name, "after", round(float(fault.after)))
```

```text
attrs.version (40, 41, 42)
0 [['leaf/b2', 'leaf/a2'], ['leaf/b2', 'leaf/a2', 'leaf/a1'], ['leaf/b2', 'leaf/a2', 'leaf/a1', 'leaf/a3', 'leaf/b1']]
604800 [['leaf/a2', 'leaf/b1'], ['leaf/a2', 'leaf/b1', 'leaf/a1'], ['leaf/a2', 'leaf/b1', 'leaf/a1', 'leaf/a3', 'leaf/b2']]
bad in runs [15, 18, 64, 78, 93]
leaf/a2 after 2278
leaf/a3 after 1246
```

In run 1 each week starts in one leaf of each hall, `first: 60%` adds one to make three of five, and the last stage takes
the rest. The leaves of the first stage are done one after another by 7,200 and stay healthy for three days, so the second stage
begins at 266,400.

In run 18 version 41 is bad for `a2` and `a3`. A leaf dies this many seconds after it gets the version, and stays dead
until another version is installed. The second stage gives it to `a2` at 270,000. `a2` dies at 272,278, and an hour later
the campaign is closed and `urgent` takes version 40 back to the leaves that had 41.

**What campaigns do not say.** An installation does not break an element by itself: a failure belongs to the element and
the version. Two versions side by side do no harm. The order in which layers of a network must be upgraded follows only from stages with
`select`, or from `start`, and the model does not show the harm of a wrong order. "One whole random hall" cannot be written in one
line, so name the hall and vary it as an axis. Damage that only a growing share of new versions does cannot be written.
A release that takes down a whole domain is a failure set of its own.

### A constant failure process

```yaml
# timed-link.yaml
units: {time: s, resolution: 1}
network:
  nodes:
    A: {detection_time: 0, fib_update_time: 0, local_repair: true}
    B: {detection_time: 0, fib_update_time: 0, local_repair: true}
  links:
    ab:
      ends: [A, B]
      capacity: 10
      time_to_failure: {mean: 100, distribution: constant}
      time_to_repair: {mean: 10, distribution: constant}
domains:
  net: {nodes: '**', spf_delay: 0, forwarding: {routing: shortest_paths, admission: none}}
demands:
  d: {source: A, destination: B, rate: 5}
questions:
  interruption: {type: loss_over_time, demands: d, horizon: 250, random_failures: {links: ab},
                 seed: 3, iterations: 1}
```

```python
from netlab_model import ask, read_model

request = ask(read_model("timed-link.yaml"), "interruption")
study = request.studies[0]
assert request.time is not None
run = study.time_runs[1]  # Occurrence zero, after the undrawn control.
print([(fault.start, fault.end) for fault in run.process_faults(request.model, request.time)])
```

```text
[(100, 110), (210, 220)]
```

The next start at 320 s lies outside the horizon.
The module hands the fault list to the simulator.
