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

## 2. Records, families and blueprints

Most sections map names to records: `network.nodes`, for example, maps the name of each node to what the model says
about it. `rules` is a list, `units` holds settings and `vars` holds named values.

### Names and holding

A name is any text without white space and without the characters `/ . [ ] $ * ~ ,`. The words `match`, `nodes` and
`links` are reserved, and so are the names of the sections except `units` and `vars`. A record that says nothing is
written `{}`, as in `edge: {}`, because `edge:` alone is a null and is refused.

A record can hold further records of its section under a holding key, so detail is added by writing deeper in the same
tree. What a record holds lies inside it, fails with it and is addressed through it, as in `DC2/hall[1]/rack[2]`.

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

The value under a holding key maps names to records, and `nodes: {}` holds none. An address, a list or a map with
`match` is refused there. To group records that already exist, use a domain (part 8).

### Common fields

These fields apply to nodes, links, physical elements, domains, demands, failures, maintenance plans, campaigns,
questions, components and results.

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `attrs` | free tags: a map of text keys to text, numbers, flags, lists or maps | none | read only where a selection, a grouping or an ordering names them; by convention, `attrs.kind` says what sort of thing the record is |
| `count` | whole number of 0 or more | one record | **defining**; `count: n` makes members `name[1]` to `name[n]` |
| `expand` | `{vars: [{i: [1, 2]}], mode: cartesian}` or `mode: zip` | none | **defining**; makes one member per row of its columns |
| `blueprint` | a blueprint's name | none | **defining**; the record takes what the blueprint holds |
| `params` | a map from a field's dotted path to its value | none | **defining**; on a blueprint, its defaults; on an instance, its own values |

### Families and members

`count` and `expand` turn a record into a family of members. `count: 4` numbers them from 1. `expand` makes a member for
each row of its `vars`, a list of columns `{<name>: <values>}`. The values of a column are names or whole numbers, or a
selection with `group_by`, which gives the distinct values of a field. By default the rows are all combinations of the
columns (`mode: cartesian`), and `mode: zip` pairs the columns position by position. The order of the columns is the
order of the indices in an address. For example, `pod: {expand: {vars: [{site: [east, west]}]}}` makes `pod[east]` and
`pod[west]`. With a single column or with `mode: zip`, `count: n` can stand beside `expand`. It makes n copies of each
row and adds their number as the last index.

To say something about particular members, write a second record whose key has an index: one member (`'leaf[3]'`), a
range (`'leaf[1..2]'`) or a counting form (part 3). It is merged with the family's record, and a key that names no
member is refused. Such a record can add a field, take its own `blueprint` or replace a fact that the family states.
With `leaf: {count: 4, hardware: {component: X}}`, the record `'leaf[3]': {hardware: {component: Y}}` upgrades one leaf.
Two kinds of value cannot be replaced this way. A defining field, such as `count`, `ends` or a demand's `rate`, must
agree between the family and its members, and a value from a blueprint is changed through a parameter, as described
next. A value set by a rule must agree with the one that the family or the member states.

### Blueprints

A blueprint is a named set of contents, and `blueprint: B` gives a record everything that `B` holds. Addresses inside
the blueprint are read from the instance, so a blueprint means the same wherever it is used.

What varies between instances is declared under the blueprint's `params`, which maps the dotted path of a field to its
default, as in `params: {leaf.count: 2}`. An instance, or one member of a family of instances, gives its own values in
its own `params`. Only declared parameters can be given, a parameter fills a field and never builds a name, and a field
that the body of the blueprint already states cannot be a parameter as well. An instance cannot simply restate a value
that comes from its blueprint, since the two statements would conflict.

A field can also be written as `required`, in the body or as the default of a parameter. Each instance then has to fill
it, through the parameter if one is declared or in its own record, and an instance that does not is refused by name. A
blueprint can use other blueprints. The parameters of a nested one are given by the nested instance's own `params`.

### Variables

A field can take its value from a variable, as in `metric: $max-metric`. The name comes either from the model's `vars`
or from a column of an `expand` around the record, as in `set: {length: $km}`. The variable stands for the whole value
of the field, and a list or a map can be supplied this way too. In an address, a variable can also fill one step or one
index: `'spine[$k]'`, `'$site/leaf'` or `'$x[$b]'`. Any other text with a `$` in it is refused.

An index variable can get its value from the address in which it stands. The key of a member record such as
`'plane[$p]'` binds `$p` to the member's number for everything under it, where it can be used in addresses and
conditions but not as the value of a field. An index variable that is written at both ends of a link and bound nowhere
above relates the ends: `ends: ['a[$i]', 'b[$i]']` joins `a[1]` with `b[1]` and `a[2]` with `b[2]` (part 4). `count`
alone binds no variable, and a variable that nothing binds is refused (`unbound-variable`).

A name can have only one source. If a member key, an `expand` column, a rule's selection, a counting form or the two
ends of a link bind a name that `vars` also defines, the model is refused with `binding-conflict`, which gives both
places. Rename one of them. Where an address binds nothing, it can read the name from `vars` several times in one
record, for example at one end of a link and in the key for that end's capacity.

`vars` maps each name to a number, a text, a flag, a list or a map. The values are literal: they cannot read other
variables or do arithmetic. A model file reads its own `vars` and those of its libraries, whereas a library reads only
its own, so a value that differs between instances reaches a library's blueprint through `params`. An unused definition
is allowed.

A value is checked as if it had been written where it is read, and the refusal names the variable where the read can be
traced. For a value supplied by `with_vars`, the refusal names that argument in place of a position in a file.

### Written models

`write_model` writes a model as one file that includes the definitions of its libraries and keeps `vars` and the `$name`
references. Reading that file and writing it again gives the same bytes. Comments, white space and YAML style of the
source are not kept, some long keys and strings are laid out differently, and a character such as `🌐` is written as
`"\U0001F310"`, while other printable text such as `Москва` or `漢字` stays as it is. The digest of the document in an
answer is that of these bytes.

### Example

This model takes a pod blueprint from a library, upgrades one leaf of the second pod, and makes an edge router for each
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

The parameter of the second pod gives it three leaves, so the two pods hold 2 + 3 uplinks. The edge routers are
addressed by the values of their column. `with_vars` makes a variant of the model with another edge role and leaves the
original as it was. Tables list their rows in the order of addresses (part 3).

## 3. Addresses and selections

An address is a path in one of the model's trees. It names an element, a whole family or a pattern of members, and a
selection can filter what an address finds. A field that takes a single element says so in its table.

### Addresses

An address is read from the holder of the record in which it stands. In a record that another one holds, a name is
looked up among the holder's records. The search does not go outward, so a name that is missing there is refused even if
the root of the section has it, and a leading `/` makes an address start at the root. Addresses in top-level rules,
failure sets and demands start at the root anyway, and so do references into another section, such as a node's
`location`, a question's `demands` or a domain's `nodes`.

The steps of an address are joined by `/`:

| Step | Names |
| --- | --- |
| `edge` | the record `edge`; for a family, every member |
| `edge[3]`, `edge[1..2]` | a member by its number, or a range of members, in increasing order |
| `pod[east]`, `long[north][a]` | an `expand` member by its values; once brackets are written, every index is written |
| `long[north][*]` | every member with `north` as its first value |
| `rack[group 2 of size 4]` | the second group of four consecutive members (the group size must divide the count) |
| `rack[position 1 in cycles of 2]` | the first member of each cycle of two (the last cycle may be short) |
| `$k`, `edge[$k]` | a variable (part 2) |
| `*` | every record at this level, as a whole |
| `**` | everything that the field can take, at this level and below |

What `**` finds depends on the field. At an end of a link or a demand it finds the leaves. In a failure set it finds
what can fail by itself: leaf nodes, links that forward, domains with a `failure` facet and every physical element. In a
rule or a domain it finds every record.

### Selections

A selection is `{<section>: <address, list or selection>, match: <condition>}`, for example
`{nodes: '**', match: {attrs.role: leaf}}`. A field that takes elements of only one section accepts a bare address too,
and a selection there may consist of `match` alone, which then filters every element of the section. A string is always
an address and never a regular expression.

In a failure set, a maintenance plan and an exclusion, a selection of links can name one direction of them:
`{links: ab, from: a}` is the direction that leaves `a`. The links are found and filtered first, and `a` must be an end
of each one that remains. Other fields take whole links and refuse `from`.

### Conditions

`match` maps the path of a field to a condition. All conditions of a map must hold, and a list of maps holds when one of
its maps does.

| Condition | Holds when |
| --- | --- |
| `v` | the field's whole value equals `v`; for a field that holds an address, the address is `v` or lies inside it |
| `[v, w]` | the value is one of the items |
| `{not: c}` | the field is there and `c` does not hold |
| `{'<': n}`, `{'>': n}`, `{'<=': n}`, `{'>=': n}` | the number compares so; the operator is quoted |
| `{contains: v}` | the field holds several values and `v` is one of them (never a part of a text) |
| `{exists: b}` | the field is there (`true`) or not (`false`) |

The path can name a field that the record declares, a tag, or the derived column `forwards`. Any other path is refused
(`invalid-condition`). A path goes through fields with `.` and through a reference into the record that it names, as in
`location.attrs.kind`. Over a list of references, the condition must hold for all of them, as in
`segments.attrs.owner: x`. A condition on the `ends` of a link gives two addresses, and it holds when each end of the
link is at or inside one of the two, in either order.

A field that is not there fails every condition except `{exists: false}`. The `length` of a physical element is an
exception. Comparing it where it is unknown is refused, and the refusal names the elements, so select the elements that
have a length first: `{physical: {physical: '**', match: {length: {exists: true}}}, match: {length: {'>': 5}}}`. A
condition on `capacity` or `metric` needs one value on every link that it filters. If the value of a link differs by
direction, only `exists` can be asked of it.

### When nothing is found

An address without `*` or `**` that finds no record is refused (`name-does-not-resolve`), and so is a selection in the
model that matches nothing (`selection-finds-nothing`). In a pattern such as `*/leaf`, a branch that has no `leaf` is
skipped.

From Python, `select(model, selection)` takes a selection with its section key and gives the rows it finds. It is less
strict and returns no rows if nothing matches.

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

The last selection keeps the spines and `west`, whose region is `us`.

`failure_pool(model, selection)` returns rows in the same form but follows the [rules of a failure
set](#10-failures-and-maintenance): `**` finds only what can fail, and an empty pool is refused unless the call has
`allow_empty=True`.

## 4. Nodes and links

The network is a tree of nodes under `network.nodes` and the links between them. A link is written under `network.links`
or inside a node that holds both of its ends. The address of a node says what it is in the network. Where it stands is
its `location` (part 6).

Only the leaves of these trees carry traffic. A node that holds nodes, or a link that holds links, forwards nothing. The
ends of a forwarding link, of a demand and of a `max_flow` question are therefore leaves, and a holder there is refused
(`names-holder`) with a message that says which leaves it has or how to select them.

### Nodes

Fields of a node (`network.nodes`; holds `nodes` and `links`):

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `location` | address of a physical place | none: the node stands in no place | **held**: a node inside another stands where its holder does, or at a finer place inside that one (part 6) |
| `requires` | `{min_up: [{physical: ..., limit: n}]}` | the node needs nothing | how many physical elements, such as power feeds, must be up for the node to be up ([part 6](#what-a-node-requires)) |
| `hardware` | `{component: C, count: n, default_optic: O}` | none | on a leaf only: the node's platform, and the optic for the ends of its links where a link names none (part 13) |
| `asn` | whole number from 1 to 4294967295 | refused where the node routes by `bgp` | the node's AS number (part 8) |
| `local_repair`, `switchover` | flag | refused where an answer depends on it | how the node reacts to a failure before routing does (below) |

Its timers and its failure process are described with [time questions](#time-facts). The derived columns are `is_leaf`
and `forwards`, and `forwards` cannot be written.

### Reactions to a failure

Routing that is computed for the failed network already goes around the failure. A router's own reaction matters only
while traffic still follows forwarding that was installed before: in a time question, and in a placement that delivers
on the forwarding of another question or a recorded table (part 11). Two flags on a node say how it reacts to a failure
that it can see.

`local_repair` is about the node's own links. With `true`, the router drops from a forwarding group the members that
leave over its failed link and splits the traffic over the others. The group can hold the next hops of ECMP or WCMP, or
the LSPs of a tunnel head. Local repair does not find a backup hop outside the group, as a loop-free alternate would, so
traffic is lost if every member has failed.

`switchover` is about a tunnel head and an LSP that failed beyond its first link. With `true`, the head moves the
traffic to the live LSPs of the same mesh (switchover in the sense of RFC 4427), and drops it if none is left. With
`false`, it keeps sending and the traffic is lost at the break. The first link of an LSP is the head's own link and
belongs to `local_repair`, so no failure falls under both.

For example, a head splits 40 over two LSPs and has `local_repair: true` and `switchover: false`. If the first link of
one LSP fails, all 40 take the other. If its second link fails, 20 are lost.

Neither flag reacts to a failure with the effect `drop`, which routers do not see (part 10). A question that depends on
a flag that is not written is refused with `missing-fact`, naming the node and the flag. One rule can set both on all
nodes:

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

### Links

Fields of a link (`network.links`; holds `links`):

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `ends` | two selections of nodes | those of the holder; without a holder, refused | **defining**, **held**; in any order |
| `capacity` | quantity in the rate unit, or a map by sending end | refused on a forwarding link | one number applies to both directions; the capacity of a holder is the sum of what it holds (part 5) |
| `metric` | whole number of 0 or more, or a map by sending end | 1 | **held** |
| `delay` | nonnegative number in the time unit, or a map by sending end | the shared delay of its carriers, else its holder's | measured one-way [propagation delay](#propagation-delay) |
| `via` | address of a carrier, or a map of carriers to circuit counts | none | the physical element that carries the link, or several in circuits (part 6) |
| `hardware` | one `{component, count, exclusive}`, or a map by end | none | on a forwarding link only: the optics at its ends (part 13) |

The failure process of a link is described with [time questions](#time-facts). The derived columns and relations are
`member` (the record that made the link), `end_a`, `end_b`, `held_by`, `forwards`, `runs_over` (part 6) and the routing
pair: `pair_a`, `pair_b`, `pair_reason`, `pair_owners`, `pair_names_a` and `pair_names_b` (part 8).

### The links that a record makes

A link record joins every node of one end with every node of the other, once for each pair of different nodes, also
where the two ends overlap. `ends: [leaf, spine]` over two leaves and two spines makes four links, and `ends: [x, x]`
over a family joins each pair of its members once. With `count: n`, the record makes the members `name[1]` to `name[n]`,
and each of them has all these links. A record that makes no link, because both ends are the same single node, is
refused.

A record joins nodes inside the node that holds it, so a link between two sites is written in a holder of both, such as
`network.links`.

To pair two sets one to one, write the same index variable at both ends. `ends: ['a[$i]', 'b[$i]']` joins `a[1]` with
`b[1]` and `a[2]` with `b[2]`. The variable can also stand in a counting form, as in
`ends: ['l[position $i in cycles of 2]', 's[$i]']`. If an end lists several addresses, each of them must contain the
variable.

A shared variable can leave nodes without a partner. With six `a` nodes and four `b` nodes, `a[5]` and `a[6]` get no
link. The model still builds, and `model.warnings` has one `UnpairedLinkEnds` for each written `ends`, with the code
`unpaired-link-ends`, the record, the shared variables and an `UnpairedEnd` for each end with nodes left over. If a
blueprint repeats the record, the warning counts the instances. Only the nodes that the ends select are counted, after
ranges, `match` and the values bound by `expand`.

### Values by direction

One number for `capacity`, `metric` or `delay` holds in both directions. A map gives each sending end its own value and
has to name both ends. Its keys are the addresses of the ends or, for a record that makes several links, the addresses
and variables that its `ends` use. For example, `capacity: {leaf: 10, spine: 40}` applies to every link between the two
families. A key that is not an end is refused, and so is a key that names both ends of one link. A rule can set such a
map for all the links it selects. Each link then takes the values of its own ends, and every key must be an end of some
selected link.

A direction with capacity 0 is left out of routing. A metric of 0 is accepted in the model, but computed routes need at
least 1, and the question is refused otherwise.

### Naming a link

The address of a record names all the links that it makes. Where one link is needed and the record makes several, add
both ends: `{link: up, from: 'leaf[1]', to: 'spine[2]'}`. A direction is `{link: ab, from: a}`, with `to` if the record
and the sending end still leave a choice. A reference that fits several links is refused with their list. The text
`up (leaf[1], spine[2])`, which tables and messages show, is not an address. Two records that join the same pair of
nodes make two separate links.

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

`up` makes four links, one for each leaf and spine, and `pairs` makes two, where `$i` agrees. The metric of `up` is not
written and therefore 1.

In the next model, a satellite link carries traffic only downwards, and another link has a different metric at each end:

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

With shortest-path routing, SAT can send 100 of the offered 150, and GW has no route to SAT. X sends its 50 over the
direct link of metric 10. Y sends its 50 through Z at a total metric of 20, because the direct link costs 30 in that
direction.

## 5. Links that hold links

A link can hold other links, as a connection between two sites holds the links between their routers, or a bundle holds
its members. The holder stands for what it holds and forwards nothing itself. The held links carry the traffic, and
failing the holder fails all of them.

The ends of a holder can name nodes that hold nodes, such as the two sites. The ends of a held link are read from the
node that has the holder, like those of any link written there, and default to the ends of the holder. Each held link
has to lie inside one link of the holder, with an end inside each of its ends. A held link inside none of the holder's
links, or inside two, is refused. Both records can use `match` in their ends.

The capacity of a holder is the sum of the capacities it holds, or 0 if it holds none, and cannot be written. Its
`metric` passes to the held links that do not state their own, and so does its `delay` where a held link has none from
its own carriers. Its `via` names one carrier and no circuit counts. A rule reaches held links by their path, as in
`dc1-dc2/wan`. If a rule names the holder but only the held links meet its `match`, it is refused, and the message names
them.

`links.column("capacity")` shows what is written, so it is `Absent()` for a holder. `links.effective("capacity")` has
the sum for a holder and the capacity of each forwarding link, as a map by sending end where the directions differ. Use
the effective value in computations.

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

### Directions of a holder

Capacities by direction are added up for the matching ends of the holder, and an inherited metric by direction follows
the same match. If both ends of a held link lie inside both ends of the holder, the match is not unique. A holder with
the ends `A` and `A/B` can contain the link `A/B/r`–`A/B/s`. That is no problem while the values are the same in both
directions, or when the whole link fails. A value or a failure by direction is refused with `ambiguous-ends`, since the
model cannot tell which end of the holder it belongs to. For a failure, name the held link and its sending end instead.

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

The physical world is a second tree, under `physical`. It has places, such as sites, buildings, rooms and patch panels,
and carriers, which join two places: fibre paths, routes, rails and segments. Two fields connect it to the network. A
node stands at a place by its `location`, and a link runs over a carrier by its `via`. A model that needs neither can
leave `physical` out.

Fields of a physical element (`physical`; holds `physical`):

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `ends` | two addresses of places | those of its chain or its holder | **defining**, **held**; an element with ends is a carrier, and one without is a place |
| `segments` | ordered list of addresses of carriers | none | the pieces that the element consists of, from end to end |
| `length` | quantity in the unit of length | the sum of its segments, else the length of its holder | a chain states a total only if a segment has no length |
| `delay` | nonnegative number in the time unit | derived from its pieces | measured one-way delay of a carrier |
| `delay_per_length` | nonnegative number, time units per length unit | that of the nearest holder | **held**; the medium. There is no default |
| `hardware` | `{component: C}` | none | priced by `capex`, or by length at `capex_per_length` (part 13) |

The failure process of an element is described with [time questions](#time-facts). The derived columns are `end_a` and
`end_b`.

### Places and carriers

A node without a `location` of its own stands where its holder does. It fails with that place and with any place that
holds it, but not with a place inside it.

`segments` lists the pieces of a chain in order. Each address must find exactly one carrier, so the members of a family
are listed one by one, and the pieces must join up: a gap, a branch or a ring is refused (`broken-chain`). A chain whose
segments all have a length must not state its own. If some have none, it can state the total, which must be at least the
sum of the known lengths.

`via` names the carrier that a link runs over. If that carrier holds others, such as the rails of a path, the link has
to name one of them (`names-two`). Both nodes of the link need a `location`, and each must match an end of the carrier:
the same place, or one inside the other (`end-outside-carrier`).

A link can also run in several circuits. `capacity: 75, via: {path-a: 2, path-b: 1}` states three circuits of 25 each,
and if `path-a` fails, the link keeps 25. A key names one carrier and can use the variables of the record. At least one
count must be positive, unless the capacity is 0.

A link has no length of its own. To select links by length, use that of the carrier:
`{links: '**', match: {via.length: {'>': 5}}}`. For links in circuits, select the carriers themselves.

### What fails together

An element fails with what holds it. A carrier also fails with the place at either of its ends and with any of its
segments, and a carrier that holds others fails when all of them have failed. A link fails with its carrier, and one in
circuits fails when it has lost them all. A failure domain takes down its members (part 8), and a node also fails when
too few of the elements that it [requires](#what-a-node-requires) are up.

The next model has two sites joined by two fibre paths, one of which holds two rails. Link `main` runs over one rail.
Link `spare` has three circuits, two over the other rail and one over the second path.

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

Cutting `path-a` takes both rails. `main` is down, and `spare` keeps one circuit of three, which is 25. Case 0 is the
healthy network. Part 10 explains how cases are made.

### What a node requires

A node stands at one place and fails with it. A router with two power feeds is different, since it stays up while either
feed works. `requires` describes this. Each item of its `min_up` selects physical elements, and at least `limit` of them
must be up. If any item is not met, the node is down, with all that it holds and all its links.

`limit` is a whole number or a share, which is rounded up, so 2 and `60%` mean the same for three feeds. Addresses start
at the root of `physical`. An empty selection is refused, and so is a limit larger than the selection.

The feeds are checked after all physical consequences, so a feed that fails with its room counts as failed. A feed that
only drops traffic (the effect `drop`) still gives power. A node that goes down does not take its feeds with it.

In this model, router `x` needs one feed of two. Feed A fails on [1, 6), and an electrician works on feed B on [4, 8):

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

`x` is down on [4, 6), when both feeds are out, and comes back when A is repaired. The demand is 8 until 5 and 12 after
that, so 8 + 12 = 20 Gb are lost.

A [health policy](#health-policies) or a [limit](#limits-on-unavailable-elements) that counts only some causes looks at
the feeds with those causes alone. The policy `faults` counts failures only. It sees feed A out and feed B working, so
for it the router is healthy all the time.

Work on several feeds acts together: the node is drained while all the feeds it needs are drained. A failure does not
extend a drain in this way. If A has failed, `drain: soft` on B moves no traffic off `x`, and `x` goes down when B does.
A [gate](#maintenance-in-time) that names a health policy of `x` holds back the work on B in that case.

### Propagation delay

The model covers one-way propagation. It does not add queuing, serialization or processing in a node, although a
measured `delay` may include a known fixed part of them. Delay has no influence on routing, which reads `metric`.

The delay of a carrier is put together from its pieces:

- A carrier with a stated `delay` contributes exactly that, and the measurement covers its whole length.
- Otherwise a chain is taken apart into its segments, which are treated the same way.
- A carrier that is not a chain and has its own `length` contributes the length times `delay_per_length`. If it takes
  its length from a holder, it consists of the holder's pieces.
- A piece with neither length nor delay is a gap. A chain that states its total length closes the gaps inside it: they
  share what remains after the lengths of all other pieces, measured ones included. For that, those lengths must be
  known, and all the gaps must have the same `delay_per_length`. A chain without a total leaves its gaps to the chain
  around it.

`delay_per_length` describes the medium, so it belongs to the pieces and is not read from a chain. In km and ms, 0.005
means 5 µs per km. In m and s, the same medium has 0.000000005. A rule can set it by material, for example for all
elements with `attrs.medium: glass`. Two rules that give one piece different values are refused (`stated-twice`).

An element that uses the pieces of its holder can state its own `delay_per_length`, as a hollow-core pair inside a glass
cable does. It then applies to all the lengths and gaps that the element takes from the holder. A piece whose delay was
measured cannot be converted to another medium, so the element is refused if its value differs from the one that belongs
to the measurement.

| Physical element or chain | Delay in ms, or what must be written |
| --- | --- |
| `NY-CLE`, 800 km of glass | 4 |
| `CLE-CHI`, 500 km measured at 3.1 ms | 3.1, although the length alone would give 2.5 |
| `north`, the chain of those two | 7.1 |
| `north` with a stated delay of 3 ms | `rule-refused` when the model is built, since `CLE-CHI` alone takes 3.1 |
| `route`, 1,500 km, with `west` measured at 7 ms over 800 km, and glass gaps | 10.5, as the gaps share 700 km. With 8 ms measured, 11.5 |
| the same route, if `west` has no length | `missing-fact` at `west`: its length is needed to close the gaps |
| the same route with gaps of two media | `missing-fact` naming the gaps: write the length of one |
| a gap or a length of unknown medium | `missing-fact` naming the piece: write its `delay_per_length` or its delay |
| a gap that no total covers | `missing-fact` naming the gap: write its length or delay, or the length of a chain around it |
| a glass pair held by a 1,400 km glass cable | 7, or 7.3 if the cable is measured at 7.3 ms |
| a pair with 0.0034 held by that cable | 4.76. If the cable is measured, `missing-rule` naming the cable: write the pair's delay |
| the same pair held by a chain of 800 km and 600 km of glass | 4.76. If one segment is measured, `missing-rule` naming it |
| a fibre with 0.0034 held by a 1,000 km duct with gaps of unknown or different media | 3.4, although the duct itself has no delay |

Nesting chains does not change the result. The layout below has 800 km measured at 7 ms, a glass gap and a glass tail of
100 km, 1,500 km in all, so the glass contributes 700 × 0.005 ms.

| Layout | Delay in ms, or what must be written |
| --- | --- |
| `whole` made of `west`, `gap` and `tail` | 10.5 |
| `sub` made of `west` and `gap`, and `whole` made of `sub` and `tail` | 10.5 |
| the same, with 1,400 km stated on `sub` in place of 1,500 km on `whole` | 10.5 |
| the same, with `sub` measured at 9.5 ms | 10, even if `sub` has no length, since no gap remains |
| the same, with `gap` lacking a `delay_per_length` | `missing-fact` naming `gap`, even if either chain states one |
| the same, with only 850 km stated on `whole` | `rule-refused` naming `whole`, whose known pieces are already 900 km long |

A link takes its own `delay` first, one number for both directions or a map that names both ends. Without one, it takes
the delay of its carriers, and without carriers that of its holder. In circuits, the carriers with a positive count must
all have the same delay. If they are known to differ, the link is refused even if it states its own delay, and each
circuit has to be written as a held link.

| Link | Delay in ms, or what must be written |
| --- | --- |
| `{via: north}` | 7.1 from each end |
| `{via: north, delay: {ny: 7.3, chi: 7}}` | 7.3 from `ny`, 7 from `chi` |
| circuits over several glass pairs of 7 ms each | 7 |
| circuits over `north` and over a `south` of 12.5 ms | `missing-rule` naming the carriers |
| no delay of its own, of a carrier or of a holder | `missing-fact` naming the link and the sending end |

A model can leave delays unknown until a question needs them. A [delay bound](#delay-bound) needs the delay of both
directions of every forwarding link, even of links that the traffic does not use. If links inside a site can be
neglected, write `delay: 0` on them.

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

A rule sets facts on all the elements that a selection finds. It is the place for what many elements have in common,
such as timers, delays or the metric of a group of links. Rules are the items of the top-level list `rules`:

| Field | Value | Notes |
| --- | --- | --- |
| `nodes`, `links`, `physical`, `domains`, `demands`, `failures`, `maintenance`, `campaigns`, `questions`, `components`, `results` | the selection, under the key of its section | exactly one of them; `blueprints`, `rules` and `health` cannot be selected |
| `match` | condition | part 3 |
| `set` | a map of fields to values | facts only: a defining or derived field is refused (`not-settable`) |
| `expand` | `{vars, mode}` | the rule applies once for each row, with the row's variables |

A rule creates nothing and overrides nothing. If records and rules state the same fact more than once, the values must
agree, and otherwise the model is refused with both places (`stated-twice`). For a field with a dotted path, this holds
for each leaf separately. Some fields collect instead: the members of a domain and the `exclude` of a demand, a demand
set or a `max_flow` question are the union of all statements (parts 9 and 11).

The order in which rules are written has no meaning. A rule that selects by a field is applied after the rules that set
this field. If rules depend on each other in a circle, or a rule sets the field by which it selects, the model is
refused and the message names the rules and fields (`cycle`).

A rule applies to elements and not to records. When it finds some of the links that a record makes, it sets the field on
those links only.

A variable that the address of the selection binds, as in `'dev[$k]'` or in a counting form, can be used as an index of
an address in `set`, for example `set: {location: 'site[$k]'}`. It cannot be a value by itself (`binding-not-allowed`).
A column of `expand` can be both. The name must not be one of `vars` (`binding-conflict`). A selection that consists of
one variable, such as `nodes: $pool`, reads it from `vars`.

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

A domain is a named set of nodes, links and physical elements with facts about the set. It can stand for things that
fail together, such as the links in a duct, for a part of the network with its own routing, or just for a group. Domains
of different uses can overlap freely.

Fields of a domain (`domains`; holds `domains`):

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `nodes`, `links`, `physical` | selection | none | the members; a holder brings all that it holds, and several statements are united |
| `domains` | a map of held domains, or a selection of domains | none | the domain contains the members of these domains too; a held one has the address `substation/feed[1]` |
| `failure` | `{}` | none | makes it a failure domain, whose failure fails its members |
| `forwarding` | a forwarding (below) | none | how the domain routes and admits the demands that no mesh takes |
| `meshes` | a map of names to meshes (below) | none | LSP meshes, each for the demands it selects |
| `drain` | `{soft: {metric: <whole number>, as_path_prepend: <whole number>} or last_resort, hard: exclude}` | none | how the routing carries out a drain (below) |
| `max_unavailable` | `{nodes, links, domains, counts}` | no limit | how much of the domain may be out at once ([limits](#limits-on-unavailable-elements)) |
| `transit` | flag | `false` | whether the routing domain carries traffic between other domains (below) |
| `spf_delay`, `decision_delay` | time | refused where an answer depends on it | how long the routing takes to compute ([time facts](#time-facts)) |
| `controller_period`, `controller_delay` | time | 30 s; refused where an answer depends on it | how often the controller of the meshes reads the network, and how long it takes to program the tunnels ([tunnels in time](#tunnels-in-time)) |
| `link_down_delay`, `link_up_delay`, `adjacency_delay` | time | 1 ms, 100 ms, 1 s | Open/R: the notice of a lost and of a returned interface, and the wait before new neighbours or metrics are published |
| `linkflap_initial_backoff`, `linkflap_max_backoff` | time | 60 s, 300 s | Open/R: how long a port that was lost stays out; doubles on each flap up to the maximum |
| `hello_time`, `fastinit_hello_time` | positive time | 20 s, 500 ms | Open/R: discovery intervals in normal and in fast mode |
| `hold_time`, `route_delete_delay` | positive time, time | 30 s, 1 s | Open/R: when a silent neighbour expires, and how late a route without a replacement is removed |
| `debounce_max` | time | 250 ms | Open/R: upper limit of the decision delay as it doubles; at least `spf_delay` |

The derived relations are `contains_nodes`, `contains_links`, `contains_physical`, `contains_domains` and `routers`.
Domains that hold or name each other in a circle are refused.

### Routing domains

A domain with `forwarding`, `meshes`, `drain` or `transit` is a routing domain. Its routers are the nodes that it names
and the nodes at the ends of the links that it names. A routing domain must not lie wholly inside another one
(`routing-domain-inside`).

A demand belongs to the routing domain that holds all its sources. Within that domain it goes to the mesh that selects
it, or else to the domain's `forwarding`. The paths are computed over the whole network, including the nodes and links
of other domains. A question about the demand is refused with `no-forwarding` if its sources are in no routing domain or
in several, or if no mesh takes it and the domain has no `forwarding`. Demands that no placement asks for are not
checked. A mesh takes only demands whose sources its domain holds, so two domains can both write
`{match: {priority: 0}}`. A demand that two meshes of its domain take is refused (`two-meshes`).

Each end of a link has a routing domain too, given by `pair_a` and `pair_b`. A link that exactly one routing domain
names under `links` belongs to it at both ends. Otherwise each end has the one routing domain that names its node, and
none if several do. `pair_reason` says how the pair was found or why it is incomplete.

### Transit

A router forwards a flow if it is in no routing domain, or if at least one of its routing domains has `transit: true` or
holds an end of the flow. Every pair of a demand or of a `max_flow` question is judged by itself. Take a demand from `s`
to `t1` and `t2` and a domain without transit that holds `t1` and `x`. The flow to `t1` can pass `x`, and the flow to
`t2` cannot. A pinned route or a support through a router that is closed to the flow is refused (`rule-refused`).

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

`d` goes from `left` to `right`, and `middle` holds neither end, so the shortest path `a-x-b` is closed. The demand
takes `ab`, which admits 4 of its 10, and 6 are `lost_capacity`. With `transit: true`, all 10 pass `middle`. A demand
from `a` to `x` could use `middle` in both cases, since its destination is there.

### Forwarding

`forwarding` is one map with the routing and its fields, such as `{routing: shortest_paths, allocation: weighted}`:

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `routing` | see below | refused | how paths are found |
| `admission` | `controlled` or `none` | `controlled` | `controlled` admits the largest amount whose split fits on every link (admission control, RFC 2753); `none` sends the whole offer, and links drop what they cannot take |
| `allocation` | `equal`, `weighted` or `optimized` | `equal` | how a router splits over its next hops; `weighted` follows `edge_weights`, or the capacities without it; `optimized` only for `shortest_paths` |
| `source_allocation` | `equal` or `optimized` | `optimized` for `centralized_te` and with `allocation: optimized`, otherwise `equal` | how the sources of one flow share its rate; `optimized` leaves it to the controller. With `equal` or `weighted` next hops only `equal` is possible |
| `edge_weights` | name of a vector in `weights` | none | with `allocation: weighted` |
| `tie_break` | `fewer_hops`, `higher_capacity`, `higher_available_capacity` or `higher_headroom` | `fewer_hops` | the choice among paths of equal metric |
| `multipath`, `parallel_edges` | flag | `true` | all equal paths or one; parallel links as several next hops or one |
| `igp` | `shortest_paths` or `open_r` | none | the routing inside each AS |
| `scope` | `next_hop`, `group` or `all_routers` | `next_hop` | whose weights the controller sets: those of the source routers for each next hop, those of the source routers by their written `forwarding_groups`, or those of all routers |
| `igp_domain`, `bgp_edge` | `{nodes: <selection>}` | refused | two disjoint sets of nodes |
| `traffic_matrix` | `forecast` or `measured` | the constant demand; refused where the demand is drawn, or changes in a time question | the demand for which paths are computed ([uncertain demand](#uncertain-demand)) |
| `headroom` | number of 1 or more | 1 | with `traffic_matrix: forecast`: how many times the forecast the paths are computed for |
| `routes`, `supports`, `weights`, `forwarding_groups` | maps of named definitions | none; `pinned` needs `routes` | written paths and shares (below) |

Each routing reads its own fields, besides `routing` and `admission`. A field that the routing does not read is refused
(`unknown-key`), and so is a named definition that nothing uses.

| Routing | Finds paths by | Reads |
| --- | --- | --- |
| `shortest_paths` | the metric, at each router | `allocation`, `source_allocation`, `edge_weights`, `weights`, `tie_break`, `multipath`, `parallel_edges` |
| `open_r` | the metric, as Open/R does | |
| `bgp` | BGP between autonomous systems | `igp`, `multipath` (BGP paths only; equal IGP paths to the next hop all stay in use) |
| `centralized_te` | a controller that places the traffic on any paths | `source_allocation`, `traffic_matrix`, `headroom` |
| `pinned` | routes written in the model | `routes`, `supports`, `allocation`, `edge_weights`, `weights` |
| `wcmp_controller` | the metric, with the weights of the groups set by a controller | `scope`, `igp_domain`, `bgp_edge`, `forwarding_groups` |

### Written routes and groups

`pinned` sends over every route in `routes`, in proportion to the route's `weight` (1 if not written). A route gives
exactly one of three things:

- `nodes`, the routers in order from source to destination;
- `links`, the links in order. The route starts at the end of the first link that the second one does not touch. If that
  does not decide it, as with a single link, write `head`, and otherwise leave it out;
- `support`, the name of an entry in `supports`, together with its `head`. A support lists the directed edges of a graph
  without cycles, such as `{link: ax, from: a}`, and can branch. `allocation` says how a router splits over the
  branches.

`forwarding_groups` give the shares of a WCMP controller. Each entry has a `router`, at most one entry for each, and a
list `groups`, whose items have a `share` and either a `link` or `children` of the same form.

In supports, groups and weights, a link is named as in part 4, with `to` where the record and the sender leave a choice.
The sender is the router of the entry, and a `from` that names another node is refused (`not-its-end`).

### Weight vectors

A weight vector lists `{router, link, value}` entries. With `allocation: weighted` and `edge_weights: <name>`, a router
splits by its entries, and `value: 0` sends nothing over a link. A router without entries splits equally. A router with
entries needs one for each of its next hops, and if one is missing the question is refused (`rule-refused`) with the
router, the link and the case.

With `entries: [{router: S, link: sa, value: 3}, {router: S, link: sb, value: 1}]`, S sends three parts over `sa` and
one over `sb`, and all other routers split equally. Without the second entry, any question in which S uses `sb` is
refused.

A next hop is a link over which the router sends traffic of the question towards its destination. Links that are never
one, such as the link back to the source, need no entry. Parallel links are separate next hops. Failures, maintenance
and drains change the next hops, and all cases of a question are checked before the first is solved. With
`multipath: false` or `parallel_edges: false` and a `tie_break` other than `fewer_hops`, every link of equal metric that
could be picked needs an entry. For `pinned`, the next hops are the edges of the support, whatever has failed.

If all next hops of a router have the weight 0, the traffic that reaches it is lost with `admission: none`. With
`controlled`, only an amount is admitted that is delivered to the last unit.

### Excluded paths

The [`exclude`](#keeping-traffic-off-named-paths) of a demand narrows the network that transit, failures and drains
leave, and shortest paths and TE choose among the remaining paths. In a network that forwards by destination, this
assumes that the demand has a forwarding context of its own, such as a topology or a VRF. The model describes the
resulting paths and not how traffic is steered into them. A computed `wcmp_controller` cannot carry such a demand
(`not-implemented`).

A pinned route or support that crosses an excluded element is refused, even in a case where that element is down anyway.
With `forwarding: {from: q}`, the check applies to the forwarding of `q`. If `q` has a recorded table, only the rows of
the table are checked.

### Open/R

Write `forwarding: {routing: open_r, admission: none}`. In a static question, all equal shortest paths are used,
parallel links included. A link costs the larger of the metrics of its two ends in both directions, and a soft drain is
added to the drained end before the larger one is taken. If the ends have 1 and 9, adding 5 to the first leaves the cost
at 9, and adding another 5 makes it 11.

An adjacency needs both directions. A link with capacity 0 in one direction is therefore never used, and a `down`
failure of one direction removes the link from the routes of the failed state. A `drop` in one direction loses the data
sent that way and leaves the routes as they are.

One routing domain has to hold every node. Static questions need no timers. A `loss_over_time` question needs
`spf_delay` on the domain and a positive `delay` in both directions of every link, and it accepts Open/R alone, without
AS numbers, or as the `igp` of BGP. A controller of meshes uses the same costs and adjacencies. Ask about the demands of
a mesh in a static question of their own.

### BGP

`routing: bgp` is for routing between autonomous systems (RFC 4271). Only a `loss_over_time` question computes it, with
a solver that supports BGP, such as NetLab-Sim. A static question that would have to compute it is refused
(`not-implemented`), BGP over Open/R included. A `max_flow` question and a table recorded for the domain need no
computation and are allowed.

The model needs one routing domain that holds every leaf node, an `asn` on every node, `decision_delay` on the domain
and a `delay` above zero in both directions of every link. The sessions follow from the AS numbers:

- A link between two AS numbers has one eBGP session between its ports.
- A link inside an AS belongs to the IGP, for which the domain needs `forwarding.igp` and `spf_delay`. Without an `igp`,
  the link is refused.
- The nodes of an AS that such links connect form a full mesh of iBGP sessions between loopbacks. Parts of an AS without
  an IGP link between them are separate meshes.

Every node announces its own address. A failure closes sessions but does not change which sessions the network has.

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

The model of BGP is simplified in these points, where a real network can differ:

| Here | In a real network |
| --- | --- |
| eBGP accepts and announces every route, so any AS carries traffic between its neighbours | without a written policy, RFC 8212 lets nothing through |
| announcements have no minimum interval (MRAI 0) | an interval slows the second and later changes |
| an AS has a full iBGP mesh over one IGP, and a node one address | there are route reflectors, or planes with an IGP each |
| among equal paths, a router announces the one without a drain inside the AS, then the one whose AS numbers are lower from left to right, then the first in node order; it still forwards over all of them | routers compare BGP identifiers |
| a session comes up in one crossing of its path | several messages are exchanged |

### Meshes

A mesh is a set of LSPs (a TE mesh group, RFC 4972). It lays `count` LSPs between each head and tail of the demands that
it selects and places their traffic on them.

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `demands` | selection of demands | refused | those of the domain's demands that the mesh carries; `match` sees the leaves of demand sets with the values they inherit |
| `count` | whole number from 1 to 10000, or `{up_to: <whole number from 1 to 10000>}` | refused | the LSPs between each head and tail: exactly or at most so many |
| `routing` | `centralized_te` or `distributed_te` | refused | a controller places the LSPs, or each head computes its own (constrained shortest paths) |
| `admission` | `controlled` or `none` | `controlled` | as in `forwarding` |
| `source_allocation` | `equal` or `optimized` | `optimized` | `centralized_te`: one head for all sources of a flow, or with `equal` one for each source |
| `prefer_headroom` | flag | `false` | `centralized_te`: among equal placements, take the one that leaves more capacity free |
| `traffic_matrix`, `headroom` | as in `forwarding` | as in `forwarding` | `centralized_te` |
| `max_metric`, `max_stretch` | number | none | `distributed_te`, one of the two: the largest metric of an LSP, or its largest ratio to the shortest |
| `min_unreserved_bandwidth` | quantity in the rate unit | 0 | `distributed_te`: a link with less unreserved bandwidth is not used; rounded up to a whole unit |
| `tie_break`, `parallel_edges` | as in `forwarding` | `fewer_hops`, `true` | `distributed_te` |

Heads are the source leaves of a flow and tails its destination leaves. Demands with the same head and tail in one mesh
share its LSPs, while each keeps its own claim when their priority is shared out (part 9). The shared LSPs obey the
restrictions of all these demands together, so an element that one of them excludes is closed to all. Demands that need
different paths belong in different meshes. All demands of a mesh must have the same priority. Answers name a mesh
`<domain>/<mesh>` and give its loads and losses.

### Priorities

Demands are placed in the order of their priority, lower numbers first, each priority on what the earlier ones have
left. Meshes and forwarding take part in the same order. Bandwidth pools per class (DS-TE, RFC 4124) are not modelled.

LSPs of `centralized_te` reserve nothing, and each mesh chooses their paths from the capacity that is free when its
priority begins. LSPs of `distributed_te` reserve bandwidth. The meshes are planned in the order of their addresses, and
each LSP first asks for its equal share of the demand. If that does not fit, it is planned with a smaller one. The LSPs
that are up then share the actual traffic equally, and each reserves what it carries. With `admission: none`, an LSP
always asks for its full share. One that gets no path carries nothing.

The next model has three meshes, forwarding for the rest, and two paths:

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

The two paths carry 800 together. After the 300 and 200 of the first two priorities, 300 are left for `backup`. `logs`,
which no mesh takes, comes last and finds both paths full. The output above is the request; delivery and loads are
computed by the solver.

### Drains

A drain (part 10) says that an element should be emptied, `hard` or `soft`, and the domain's `drain` says how its
routing does it. A node follows the domains that hold it, and a direction of a link follows the domain at its sending
end. A drain is refused with `no-drain-policy` if no routing domain holds the element, if its domain has no policy for
that drain, or if several domains hold the node and their policies differ.

- `hard: exclude` removes the element from routing. A demand from or to a node drained this way delivers nothing.
- `soft: {metric: M}` adds M to each drained direction. For a node, these are its outgoing directions, and with
  `shortest_paths` the cost of its own address rises by M as well. That corresponds to raising the metric on all
  interfaces of a router including the loopback, and it makes other routers prefer a different BGP next hop of equal IGP
  cost. The first hops of the drained node all rise equally, so its own choice of paths does not change. The metric rise
  can also stand for a drain by AS-path prepend or MED in a network that is modelled without BGP.
- `soft: last_resort` avoids the drained directions as long as any other route exists. For a node, these are its
  outgoing directions and its address. In TE, a path over two such directions ranks behind a path over one, and a
  direction is avoided only while the traffic fits elsewhere.
- `soft: {as_path_prepend: N}`, only for `bgp`, makes the paths through the element N numbers longer, from 1 to 255. A
  drained node repeats its own AS number N more times towards other ASes. Towards its own AS it sends N copies of a
  number reserved for the drain, the largest private 32-bit AS number that no node has, because its neighbours would
  reject their own. A drain of a link from A to B makes B prepend in what it announces to A, and a drain in both
  directions affects both ends. The drains of a node and of a link add up.

Under `bgp`, `as_path_prepend` is required, and with an `igp` so is `metric`, which then applies to the links inside the
AS. `hard` and `last_resort` are not available there, so a [health policy](#health-policies) can only drain softly. A
small N may move nothing: if the other way out is two numbers longer, one more copy does not help. This is not refused,
because traffic must stay when there is no other way out, and it shows as loss when the element goes down. A computed
question with a TE mesh is refused if one of its states needs a prepend. A drained link inside an AS needs only the
metric.

What a drained address means depends on the routing:

| Routing | With `metric: M` | With `last_resort` |
| --- | --- | --- |
| `shortest_paths`, `wcmp_controller` | reaching the address costs M more | a drained address is used only if no other member of the pool is reachable |
| `open_r`, alone or as `igp` | no extra cost, since the last link already has the metric of the receiving end | refused |
| `bgp` with `igp: shortest_paths` | reaching the address inside the AS costs M more | refused |
| `centralized_te`, `distributed_te` | no effect at the address, since TE works on the metrics of links | a drained tail is used only if no other tail fits |
| `pinned` | no effect, since the routes are written; `hard` still removes the element | no effect |

With `last_resort`, an address that is not drained is preferred even if the way to it has drained directions. With
`metric` and hop-by-hop routing, raising the cost of one of two equal exits moves the whole of a pooled demand to the
other, while a demand to the drained exit alone still reaches it.

An element that several tasks drain at the same time is drained once, and hard if any of them asks for it (part 10). A
node and a link of it are different elements, so both add their metric. If node `X` and link `X-Y` are drained with M of
10, a metric of 3 becomes 23 from `X` to `Y` and 13 from `Y` to `X`, and the address of `X` costs 10 more. A metric that
reaches 2^62 is refused (`engine-refused`), with the direction and the drains that contribute to it.

The last model has a shared duct as a failure domain and two routing domains:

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

`duct-7` contains both links, so the failure set `duct` cuts them together. Each link has `east` at one end and `west`
at the other. A demand from `dc1` belongs to `east` and is routed by its `forwarding` all the way to `dc2`.

## 9. Demands

A demand is traffic from some leaves of the network to others at a given rate. Demands can be collected in sets, which
give them a common priority, scale and restriction on their paths. The routing domain of its sources carries a demand
(part 8).

Fields of a demand (`demands`; a record that holds `demands` is a set):

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `source`, `destination` | selection of leaf nodes, which can have `group_by: <field>` | refused | **defining** |
| `rate` | quantity in the rate unit | refused | **defining**; may be 0. In a family, each member has the full rate |
| `mode` | `pairwise` or `combine` | refused where an end has several leaves | **defining**; how several leaves share the rate |
| `group_mode` | `per_group` or `group_pairwise` | refused where both ends are grouped | **defining**; how the groups of two grouped ends are paired; only for that case |
| `priority` | whole number | none; if no demand of a placement has one, they all share one priority | **held**; lower numbers are placed first. A placement needs it on all its demands or on none |
| `scale` | number of 0 or more, a series, or `{mean, distribution, sigma}` | 1 | multiplies the rate, together with the scales of all sets around the demand ([uncertain demand](#uncertain-demand), [demand profiles](#demand-profiles)) |
| `exclude` | a capture target or a list of them | nothing | nodes, links and directions that the traffic must not use ([below](#keeping-traffic-off-named-paths)) |

A set has only `demands`, `priority`, `scale`, `exclude` and the common fields. The derived columns are `is_set`,
`source_group_by` and `destination_group_by`.

A selection can use any of these fields, as in `{demands: '**', match: {source: DC1}}`. An unwritten priority stays
absent there, so a mesh for `priority: 0` takes only demands with a written or inherited 0, although requests and
answers show 0 for the single implicit priority.

### Several leaves at an end

With `pairwise`, every pair of a source and a destination gets an equal, fixed share of the rate, so cutting off one
pair loses only that share. With `combine`, the sources form one pool and the destinations another. A demand from a leaf
to itself is set aside as `self_pair` and is neither delivered nor lost.

`group_by` splits an end into groups of leaves with the same value of a field. A leaf without the field is refused, and
a `match` can leave it out. The rate is then divided equally among branches. If one end is grouped, each of its groups
forms a branch with the whole other end. If both are, `per_group` makes a branch for each value that both ends have, and
`group_pairwise` one for each ordered pair of different values. `per_group` without a common value is refused.

A rate that does not divide into equal whole units gives one unit more to the first branches or pairs. Branches are
ordered by the value of the group, numbers before text, and pairs by address, `x[2]` before `x[10]`. With
`resolution: 1`, two groups with the values 2 and 10 get 6 and 5 of 11 units.

Traffic without a path is lost. It is excused only if an end of the demand is itself down. With `pairwise`, a source or
destination that is down excuses the share of its own pairs. An end that is drained, or that drops traffic (part 10), is
not down, so its traffic counts as offered, and what does not arrive is lost.

### Sharing within a priority

Priorities are served in order, and each keeps its paths, traffic and reservations. All demands of a priority must have
the same admission.

With `admission: controlled`, the pairs and pooled branches of a priority take turns of one unit. The next turn goes to
the smallest `(2x + 1)/(2a)`, where `a` is what a claim asks for and `x` what it already has, and a tie goes to the
first address. Similar requests therefore get similar shares, but a small request can come away with nothing next to a
very large one:

| Requests | Capacity | Admitted |
| --- | --- | --- |
| 10, 10 | 9 | 5, 4 |
| 16, 8 | 12 | 8, 4 |
| 100, 1, 1 | 2 | 2, 0, 0 |

A claim on fixed paths must fit each unit into its installed split. A controller takes the cheapest way that is still
open and may move its own earlier traffic. A claim that cannot place a unit waits until the end of the round, when
controllers release what they no longer use. Placement ends when all claims are served or a round adds nothing.

The turns do not look ahead. Suppose two tails, one cheap and one dear, are each reached over a link of one unit. If a
claim that could use either takes the cheap one, a later claim that can only use the cheap one gets nothing, although
both could have been served.

With `admission: none`, all requests are sent at once. A link that cannot carry everything passes its units one at a
time to the demand with the largest ratio of arrivals to units already passed plus 1, and ties go to the first address.
Requests of 8 and 4 on a link of 9 keep 6 and 3, and the rest is dropped there. Within a demand, the units are shared
the same way between its sources. If losses depend on each other in a cycle that does not settle, the case has a
forwarding failure and no loss.

Where routing chooses the paths, what one priority leaves for the next depends on that choice, which the language does
not fix.

In this model, `gold` is placed first, and `bulk`, whose rate of 4 is scaled to 8, gets what is left:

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

The request lists the demands by priority. The two sources of `gold/pairs` offer 5 each. `ngraph run demands.yaml`
places them first and delivers 5 from `s1` and 2 from `s2`. `bulk/b` then delivers 5 of its 8 over what is left of
`s1-t`.

### Uncertain demand

A forecast has an error. Write its spread as the `scale`, and a placement or a time question with `iterations` and
`seed` draws the demand of each case or run, together with the failures if the question has any.

| Field of `scale` | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `mean` | number of 0 or more, or a series | refused | mean of the factor; 1 keeps the forecast as the mean |
| `distribution` | `lognormal` | refused | never negative |
| `sigma` | positive number, or a series | refused | standard deviation of the logarithm of the factor, which past forecasts give as that of ln(actual / forecast) |
| `redraw` | `{every, correlation}` | one draw for the whole time | the error changes with time ([demand profiles](#demand-profiles)) |

There is one draw for each record that has the map. All demands of a set with the map therefore grow and shrink
together. If each demand has an error of its own, write the map on the demands, for example by a rule on `matrix/*`.
Maps on nested sets multiply. A demand with several leaves is drawn once and then divided. The random numbers depend
only on the seed, the number of the draw and the address of the record, so adding another demand or failure does not
change them. The language does not limit `sigma`, but a draw whose factor is rounded to 0 in 64 bits is refused
(`range`).

Case 0 is the healthy network with the mean demand, and each draw adds a case. A placement of drawn demand needs
`iterations`. `max_scale` searches with the mean demand instead and says so in its answer.

A controller may have laid its tunnels before the traffic changed. A `centralized_te` forwarding or mesh must therefore
say for which demand they are laid if it carries drawn demand, or if drawn demand of the same or an earlier priority can
take capacity from it (`missing-rule`). This is checked before any path is known, so it applies to every part of the
network that is connected to the drawn demand.

- `traffic_matrix: forecast` computes the paths and their shares for the mean demand in each failure state and sends the
  drawn demand over them. With `headroom: 1.8` they are computed for 1.8 times the mean. Demand that does not fit in
  that computation has no tunnel and is lost for lack of capacity. Headroom above 1 needs one forwarding or one mesh
  that carries all the demand of the domain in the question.
- `traffic_matrix: measured` computes the paths for the drawn demand of each case.

`admission` still decides what happens to demand that does not fit on these paths. Other routing that depends on the
volume cannot be combined with drawn demand (`not-implemented`): `distributed_te`, `wcmp_controller`,
`allocation: optimized` and the tie breaks `higher_available_capacity` and `higher_headroom`. Shortest paths with equal
or written weights, `pinned`, `bgp` and `open_r` do not read the volume and need no field. `max_scale` computes paths
for each demand that it tries, whatever `traffic_matrix` and `headroom` say.

In a `loss_over_time` question, constant `mean` and `sigma` give one draw per run, which the network carries from zero
to the horizon through all failures and maintenance. Run 0 has the mean demand. `Request.run_amounts(study, run)`
returns the opening offer of a run, and draw 5 has the same factor as draw 5 of a placement with the same seed. A
`centralized_te` mesh needs `traffic_matrix: measured` here, also with a profile, because its controller works from the
traffic that it reads during the run. A gate question that draws demand does so independently of the run, even with the
same seed, since whoever approves the work does not know the traffic to come.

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

A `scale`, `mean` or `sigma` can be a series, which changes it with time:

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `values` | list of numbers | refused | each value holds for one step |
| `every` | positive time | refused | the length of a step |
| `period` | time, equal to the number of values times `every` | the series does not repeat | repeats the series |
| `start` | time, also negative | 0 | when the first value begins |

A series without `period` has to cover the whole interval of a time question, or the instant of a static one. Otherwise
the question is refused (`range`). Variables can supply a whole series or a part of it.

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

Scales of nested sets multiply, so a weekly series on an outer set can lower the values of a daily one on weekends. To
use observed rates, write `rate: 1` and the rates as the series.

`redraw: {every: 1800, correlation: 0.9}` lets the error of a drawn scale change with time. Both fields are required,
and the correlation is a number from −1 to 1. The steps are counted from time zero, independently of any series. At each
step the standard normal `z` of the draw becomes `ρz + sqrt(1−ρ²)ε` with a new independent `ε`, and the factor at time
`t` is the mean times `exp(σ(t)z − σ(t)²/2)`. Without `redraw`, the first `z` holds all the time, even if a series
changes `sigma`. A fixed error of the forecast and a changing one can be combined on two nested sets.

A static question about demand with a series or a `redraw` needs `at`, the time that it asks about. The draw of a
placement at that time is that of a time question with the same seed. `max_scale` uses the means at that time. With
`forwarding: {from: q}`, both questions must have the same demand at their times. A gate question takes its time from
the run and uses draws of its own if it has `iterations`, or else the means. How a solver reads the demand over time is
described under [demand timelines](results.md#demand-timelines).

### Keeping traffic off named paths

`exclude` keeps a demand off certain nodes, links or directions that other demands can still use. It holds in
placements, `max_scale` and wherever else the demand appears. A demand has to observe its own exclusion, those of all
sets around it and those that rules add to any of them. A rule can add restrictions but never remove one. Tags that
other rules set are seen, since `ask` resolves the selections after all rules.

An item is written like a [capture target](#15-recorded-forwarding-tables):

- `L` names a node or a link from the root. If both have that name, write the section. The holder of nodes stands for
  its leaves and the holder of links for the links in it.
- `{links: '**', match: {attrs.leased: true}}` names all links with the tag.
- `{links: L, from: A}` names the direction of L that leaves A and leaves the other one usable. Add `to` if several
  links fit.
- `{links: {links: '**', match: {attrs.leased: true}}, from: A}` names this direction of all links with the tag. `A`
  must be an end of each. A `match` directly beside `from`, or a `to` without `from`, is refused.

A drain with `last_resort` does not reopen an excluded element. If no permitted path is left, the traffic is `lost_path`
and not excused. Excluding an end of the demand itself is refused by `ask`, even if its rate is 0. With a recorded
table, the rows that the traffic reaches are checked, and no path is computed.

In the first example, users can cross the leased link L, and replication must take the detour:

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

With `exclude: {links: L, from: A}` on replication, the readings from A to C are the same, while a demand of 8 from C to
A with that exclusion can still use L. The next script shows what the request excludes and asks the same questions
without the exclusion:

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

In the second example, two planes meet at the router R. To keep `blue` in plane 1, exclude the links of plane 2,
although they are cheaper. Excluding R would cut both planes. A new link of plane 2 is covered only if it has the tag.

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

The third example shows why demands with different restrictions belong in different meshes. In `leased.yaml`, give both
demands priority 0 and carry them by `centralized_te` with `count: 1`, once in one mesh and once in two. With whole
units the results are:

| Layout | User delivered | Replication delivered | Loads |
| --- | --- | --- | --- |
| One mesh, no exclusion | 4 | 6 | L 10 |
| One mesh, bulk excludes L | 4 | 6 | ab 10, bc 10, L 0 |
| Two meshes, no exclusion | 4 | 6 | L 10 |
| Two meshes, bulk excludes L | 6 | 8 | L 6, ab 8, bc 8 |

The LSPs of the common mesh may use only what every member may use, so users leave L as well. The total stays the same,
and only the loads show the detour.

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

The last example compares computed paths with a recorded table. Only L exists, and replication excludes it:

| Answer | Offered | Admitted | Unadmitted | Delivered | Dropped | Lost path | Lost capacity |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Computed `snapshot` | 8 | – | – | 0 | – | 8 | 0 |
| Replay from `snapshot` | 8 | – | – | 0 | – | 8 | 0 |
| Recorded table sends over L | Refused at A's row, naming replication and L from A | | | | | | |
| Recorded drop at A, controlled | 8 | 0 | 8 | 0 | 0 | 0 | 0 |
| Recorded drop at A, `none` | 8 | – | – | 0 | 8 | 8 | 0 |

The computed rows are the same under either admission. A recorded table that sends over L contradicts the exclusion, and
one that drops at A loses the traffic by its own rules.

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

## 10. Failures and maintenance

A failure set says what may fail, and a maintenance plan what is taken out of service for work. A question names them.
Each failure record that it names becomes a study of its own, with the cases that the record can produce and their
chances.

### Failure sets

Fields of a failure set (`failures`):

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `nodes`, `links`, `physical`, `domains` | selection | none | **defining**; exactly one: the pool of elements that can fail |
| `match` | condition | none | **defining**; filters the pool |
| `from` | address of a node | the whole link | with `links`: the direction that leaves this end of each link left after `match` |
| `any` | whole number of 1 or more, or `all` | refused where the pool has several elements | **defining**; every combination of so many elements, or all at once |
| `probability` | number from 0 to 1, or `steady_state` | none | **defining**, in place of `any`; each element fails by itself with this chance, or with [the share of time it is in repair](#failure-rates-and-availability) |
| `weight_by` | path of a field | none | **defining**; with a number in `any`: elements are picked in proportion to the field |
| `effect` | `down` or `drop` | that of the mode, otherwise `down` | what happens to the elements |

The derived column is `failure_kind`: `set`, `policy` or `group`.

A name or `*` puts an element into the pool as a whole, while `**` puts in everything that can fail by itself. The link
`A-B` that holds other links therefore fails once, with all of them, and with `A-B/**` each of them fails by itself. A
pool of one element needs neither `any` nor `probability`. An empty pool is refused, and so is `any` larger than the
pool.

With `weight_by`, every element of the pool must have the field, and an element with the weight 0 is never picked. When
several are picked, they are picked one after another, each in proportion to the weights that remain.

`failure_pool(model, selection)` shows the pool of a selection without a failure set (part 3).

If `match` reads a field that [campaigns](#campaigns) set, nothing may match before they do, and the pool is then
checked for each question that uses the set. A static question compares the values from the start, except that a
question asked on the state of a run sees the [capacities](#capacity-in-a-campaign) that links have in that state. A run
whose gate would need other values that campaigns change [is refused](#campaigns).

### Policies and groups

A policy is a failure record with `modes`, a list of alternatives
`{weight: <number>, effect: <down or drop>, failures: [...]}`. One mode happens, with a chance in proportion to its
weight, and all sets in it fail together. The weights must not be negative, and one at least must be above zero. The
`effect` of a set takes precedence over that of its mode.

`expand_groups: true` on a policy also fails, one at a time, the failure domains that a failed element is a direct
member of, each with everything it contains. A held or named domain is a direct member, and what lies inside it is not.
Only the elements that a set selects count, so a link that goes down with its node or cable does not fail its domains.

A record that holds `failures` is a group, and a question that names it asks about each set in it.

### Cases and effects

Case 0 is the starting state. In a static question it has no failures, but the drains of the maintenance state apply. A
[replay](#15-recorded-forwarding-tables) or a [gate](#maintenance-in-time) can start with failures that already exist.

Every other case lists what is down or dropping once all consequences are drawn (part 6). An element that is `down` is
removed from routing. One with `effect: drop` still takes part in routing and admission but loses the traffic that is
sent through it, and for a node also the traffic from and to it. If both apply to an element, it is down. A demand is
excused only if its own end is down, and dropped traffic counts as `lost_path`.

A place that drops makes the nodes in it drop, and a carrier the links over it. A drop that would hit only some of the
live circuits of a link is refused (`not-implemented`). Write the circuits as held links in that case, or use
`effect: down` if routing notices the loss.

A triangle with three failure records gives three studies:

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

`flaky` fails nothing with the chance 7/8 × 7/8 = 49/64. `any-link` always fails one link, so its healthy case has the
chance 0 and is still case 0. When `ngraph run failures.yaml` solves the question, the demand takes `ac` while it is up
and delivers 6 of its 10, and with `ac` down it takes a–b–c and delivers all 10.

The next model compares `down` with `drop` on the same triangle:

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

With `cut`, all 10 go over a–b–c. With `gray`, routing does not see the failure: 6 are admitted on `ac` and lost, so of
the 10 offered 6 are `lost_path` and 4 `lost_capacity`. `gray-back` drops only what `c` sends, and the demand still
delivers 6.

### Exact and drawn studies

Without `iterations`, a study is exact and has every case of every mode with a weight above zero, each with its exact
chance. A study of more than one million outcomes is refused (`not-implemented`). With `iterations` and `seed`, `ask`
draws the cases instead. In a static question on the network as written, cases with the same consequences are combined.
Case 0 has the count 0 if no draw produced it, and the others follow in the order of their first draw. Each case has its
count and its direct causes, and the trace keeps the index of the first draw, the mode and the picks.

The draws can be reproduced outside the package:

- Draw `i`, counted from 0, uses Python's `Random` seeded with `[seed, i]` as compact UTF-8 JSON. The processes of time
  questions use the same encoding, with the element and `time_to_failure` or `time_to_repair` in the key. A [gate
  question](#maintenance-in-time) has `["gate", seed]` in place of `seed`, also for its demand, so its draws are
  independent of any run.
- The first uniform number picks the mode: the first one whose cumulative weight exceeds the number times the total
  weight.
- The sets of the mode follow in written order, with the elements in the order of the pool. `any: all` takes the pool. A
  `probability` uses one number for each element, which fails if the number is below the probability. `any: k` is
  `Random.sample` of k positions, or with weights the k smallest `log(-log(u)) - log(weight)`, with one number `u` for
  each element of positive weight.

### Maintenance plans

A plan under `maintenance` selects elements and says what happens to them:

| Field | Value | Unwritten |
| --- | --- | --- |
| `select` | a selection of nodes, links, physical elements or domains; `from` is allowed on links | the elements come from the [campaigns](#campaigns) that name the plan, and no question can name it. A rule cannot set it (`not-settable`) |
| `phases` | list of phases, each of which lasts until the next one starts | refused. `[]` is work that takes nothing out of service, for campaigns |

| Field of a phase | Value | Unwritten |
| --- | --- | --- |
| `after` | time from the start of the task | 0, for the first phase, which always starts then; later phases must follow in order |
| `drain` | `soft` or `hard` | each phase has either `drain` or `effect` |
| `effect` | `down`: the elements fail with all consequences | |

A soft drain moves traffic away where there is another path, and the element stays usable. A hard drain excludes the
element, including the own traffic of a node, and does not excuse a demand. The `drain` of the routing domain says how
either is done (part 8). An upgrade that drains a node, reloads it and lets routing settle has the phases
`[{drain: soft}, {after: 600, effect: down}, {after: 2280, drain: soft}]`.

Each selected element is one task, and a holder or a domain is one task for all that it contains. A task on a physical
element, such as a cable or a site, drains the nodes and links that would go down with it. A link that would only lose
some circuits stays in service, and loses them during `effect: down`.

Tasks at the same time act together. With work on both cables of a link that has a circuit on each, the link is drained,
and it goes down when both cables are down. A soft drain of either cable makes the drain of the link soft, unless the
link would be down or drained hard without that cable. A failure never extends a drain in this way. Draining a node
always includes its address, so a node cannot be taken out of transit alone. To drain one direction of a link, select it
with `from`.

### Maintenance in static questions

A static question has no clock. It asks about every effect that a task has in some phase, so the upgrade above gives a
soft drain and a failure. Only a [time question](#19-time-questions) goes through the phases, and only it reads
durations, order, windows and gates.

`maintenance: [upgrade]` asks about every state that the [limits](#limits-on-unavailable-elements) of the domains allow,
that is every set of tasks, starting with the empty one, then by size and by address. If tasks have several effects,
each combination of them is a state. Several plans in the list can overlap, and the limits count all of their tasks.
`maintenance: {upgrade: {any: 1}}` asks about each task alone and leaves out the empty state.

An address stands for all plans that it finds, so with `expand` a record becomes a family such as `os[1]` and `os[2]`,
and `maintenance: [os]` includes both. A rule such as `{maintenance: '*', set: {phases: [{drain: soft}]}}` states what
plans have in common.

The failures of the question come on top of each state, and its case 0 is the state without them. In a state with a task
that is down, every set of causes keeps a case of its own. Draws of failures are the same in all states, and states have
no chances. A question with more than one million states is refused, and so is an exact one where states times cases
exceed that number. Use `{plan: {any: 1}}`, a lower `max_unavailable`, or `iterations` and `seed`.

The identity of a task has the address of the plan, the section and the element, and its effect if the plan has several.
A direction appears as the link with the node that sends.

In the next network, soft drains on A, B and C raise the metric of the path over A from 20 to 1020 and that over B and C
from 15 to 2015, so all 8 take the path over A. With `soft: last_resort`, both paths have marks, and the ordinary metric
chooses B and C. With `drain: hard`, there is no path and nothing is delivered.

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

In the following model, `west` allows one of its nodes to be out at a time. B and C are therefore never drained
together, which the plan would otherwise include, along with all three tasks at once.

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

Work on a cable drains the link that has only that cable, and leaves alone the one with a second circuit elsewhere:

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
| `nodes` | the leaf nodes in the domain, at any depth | no limit |
| `links` | the forwarding links in the domain | no limit |
| `domains` | the domains that it holds or names itself | no limit |
| `counts` | which sources use the limit: a list of `failures`, `maintenance` and `health` | all three |

A limit is a whole number or a share of all such elements, rounded down, so 10% of 25 is 2. A limit on a kind that the
domain does not contain is refused. If domains overlap, all of their limits hold.

An element is out while it fails or drops, and during a task from its start to its end, in every phase. The task counts
for everything that would be down if its element were, so a node counts with its links. The same holds for a health
policy that drains a group, and for tasks, drained groups and failures that take an element down only together, if
`counts` names each of their sources. An element that is out for several reasons counts once. A held domain is out when
all its leaf nodes are, and all its links that end at none of them, or, if it has no nodes or links, all its physical
elements.

Static questions apply the limits that count `maintenance` to sets of tasks. Time questions apply all limits to each
start ([maintenance in time](#maintenance-in-time)).

### Failure rates and availability

Cable cuts are usually counted by length and time, for example one cut per 1000 km and year. In the `time_to_failure` of
a physical element, write such a count as a `rate` in place of `mean`:

| Field of `rate` | Value | Notes |
| --- | --- | --- |
| `events` | number of 0 or more | failures counted |
| `length` | positive number | along this length, in `units.length` |
| `duration` | positive number | over this time, in `units.time` |

An element of length L then has the mean time to failure `duration × length / (events × L)`. For a chain, L is the sum
of its segments. The failures have no memory, so the distribution is `exponential`, and no other is accepted. An element
of length 0 and one with 0 events never fail. An element without a length is refused, and so are a chain and one of its
segments selected together, since the segment would fail twice. Nodes and links have no length. Give the rate to the
physical element that they use.

`probability: steady_state` turns times into a chance. An element with the mean time to failure M and the mean time to
repair R is in repair at a random moment, long after the start, with the chance `R / (M + R)`. Only the means count, not
the distributions. It works on nodes, links and physical elements, and needs both `time_to_failure` and `time_to_repair`
on each. Elements fail independently of each other, so describe a common cause such as a shared duct as an element of
its own. The sets of one mode must not count a failure twice: two of them with `steady_state` cannot select the same
element, nor a chain and one of its segments at a rate. More than 19 elements in an exact study pass the limit of one
million outcomes, which then needs `iterations` and `seed`.

Here are two routes of 100 km and 250 km, cut once per 1000 km and year and repaired in 9 hours:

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

The short cable fails once in 31536000 × 1000 / 100 = 315360000 s, or ten years, and is in repair for 32400 / (315360000
+ 32400) = 0.0001027 of the time.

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
