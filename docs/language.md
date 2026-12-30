# The NetLab modelling language

This reference describes what each section of a NetLab model means and shows how to read it from Python.
[Results and outcomes](results.md) covers the Python calls, model tables and answers, and
[known modelling limits](limits.md) lists the forms and questions that the packages cannot handle and suggests what to
write instead.

To try an example, [install NetLab-Model](../README.md#install), save each YAML block under the name in its first
line and run the Python code in the same directory.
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

A name is nonempty text without white space and without the characters `/ . [ ] $ * ~ ,`. The words `match`, `nodes` and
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
of each one that remains. Where a selection takes whole links, write
`links: {link: ab, from: a, to: b}` to name one wire by its two ends. Both ends are required and their order does
not matter. A bound address variable can stand in any of the three addresses, as in
`links: {link: up, from: 's[$k]/a', to: 's[$k]/b'}`. To filter that wire, put the wire address under `links` inside
the selection and put `match` beside it, as in `{links: {link: ab, from: a, to: b}, match: {capacity: 10}}`.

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
| `asn` | whole number from 1 to 4294967295 | refused where the node routes by `bgp` | the node's AS number (part 8); outside a `bgp` domain it has no effect on routing, and [`model.warnings`](results.md#inspect-a-model) says so |
| `ebgp_export` | `all` or `own` | `all` | what a node announces to other AS under `bgp`: the route that it selected for each address, or only those with an empty AS path ([part 8](#what-an-as-announces)) |
| `allowas_in` | whole number from 0 | `0` | how many times the AS path of a route may have the number of the node's own AS for the node to accept it under `bgp` ([part 8](#what-an-as-accepts)) |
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

An end is the same key in each spelling of its address. For a link written inside the node `S`, `r` and `/S/r` are one
end, and a rule or `links.column` can also write `S/r`. If two statements give one end different values, both are
refused. The keys of `hardware` (part 13) work the same way, also in a condition: `match: {hardware./S/r.component: O}`
finds the optic that the record gives to `r`. The table shows a key of `hardware` in the shortest spelling, here `r`, and
for a link at the root without a leading `/`. A key that stands for several ends, such as `leaf` for all members of a
family or `b[$k]`, keeps its own name, and a condition has to use that name.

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
| `set` | a map of fields to values | facts only: a defining or derived field is refused (`not-settable`), and so is every field of `results`, since a table is written by its producer |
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
| `controller_period`, `controller_delay` | positive time, time | 30 s; refused where an answer depends on it | how often the controller of the meshes reads the network and how long after a read it sends the new tunnels ([tunnels in time](#tunnels-in-time)) |
| `link_down_delay`, `link_up_delay`, `adjacency_delay` | time | 1 ms, 100 ms, 1 s | Open/R: the notice of a lost and of a returned interface, and the wait before new neighbours or metrics are published |
| `linkflap_initial_backoff`, `linkflap_max_backoff` | time | 60 s, 300 s | Open/R: how long a port that was lost stays out; doubles on each flap up to the maximum |
| `hello_time`, `fastinit_hello_time` | positive time | 20 s, 500 ms | Open/R: discovery intervals in normal and in fast mode |
| `hold_time`, `route_delete_delay` | positive time, time | 30 s, 1 s | Open/R: when a silent neighbour expires, and how late a route without a replacement is removed |
| `debounce_max` | time | 250 ms | Open/R: upper limit of the decision delay as it doubles; at least `spf_delay` |

The derived relations are `contains_nodes`, `contains_links`, `contains_physical`, `contains_domains` and `routers`.
Domains that hold or name each other in a circle are refused.

With `links: {link: ab, from: a, to: b}`, only the named wire of `ab` belongs to the domain. If the domain fails,
both directions of that wire go down. An address whose two ends identify no wire is refused.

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
AS numbers, or as the `igp` of BGP. The LSPs of [meshes](#meshes) are laid over the same adjacencies and by the same
costs. In a static question, ask about the demands of meshes and about the others separately.

### BGP

`routing: bgp` is for routing between autonomous systems (RFC 4271). A `loss_over_time` question follows the changes of
the routes on a clock, and `placement` and `max_scale` use the routes on which the network
[settles](#settled-bgp). A `max_flow` question and a table recorded for the domain need no routes.

The model needs one routing domain that holds every leaf node, with an `asn` on each leaf. A time question also needs
`decision_delay` on the domain, with an `igp` also `spf_delay`, and a `delay` above zero in both directions of every
link. The sessions follow from the AS numbers:

- A link between two AS numbers has one eBGP session between its ports.
- A link inside an AS belongs to the IGP, for which the domain needs `forwarding.igp`. Without it, the link is refused.
  Under `bgp`, both `shortest_paths` and `open_r` use a link only while it has capacity in both directions. Two links
  with one direction each do not make up for it.
- The nodes of an AS that have an IGP path to each other form a full mesh of iBGP sessions between loopbacks. Parts of an
  AS without such paths between them are separate meshes.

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
| a router accepts every route without its own AS number and, without `ebgp_export: own`, announces every route that it selected, so any AS carries traffic between its neighbours | without a written policy, RFC 8212 lets nothing through |
| announcements have no minimum interval (MRAI 0) | an interval slows the second and later changes |
| an AS has a full iBGP mesh over one IGP, and a node one address | there are route reflectors, or planes with an IGP each |
| among equal paths, a router announces the one without a drain inside the AS, then the one whose AS numbers are lower from left to right, then the first in node order; it still forwards over all of them | routers compare BGP identifiers |
| a session comes up in one crossing of its path | several messages are exchanged |

#### What an AS announces

`ebgp_export` on a node is its export policy for all its eBGP sessions. A router selects one route for each address,
even if it forwards over several equal ones. With `all`, the default, it announces this route, so its AS carries traffic
between its neighbours. With `own` it announces the route only if its AS path is empty before the router adds its own
number. Such a route leads to an address of its own AS, also if the router learned it over iBGP. Routers are often given
this policy as a filter on the AS path `^$`. If all nodes of an AS have it, the AS carries no traffic between its
neighbours. iBGP announces the same routes in both cases, so the nodes of the AS still reach everything that it learned.

One rule gives the policy to all sites of a network, and a [variable](#variables) in it lets a study compare
both:

```yaml
# site-export.yaml
vars: {site_export: own}
network:
  nodes:
    site: {expand: {vars: [{as: [65101, 65102, 65103]}]}, asn: $as}
    plane: {expand: {vars: [{as: [65001, 65002]}]}, asn: $as}
  links:
    enter: {ends: [site, plane], capacity: 100}
rules:
  - {nodes: site, set: {ebgp_export: $site_export}}
domains:
  wan: {nodes: '**', forwarding: {routing: bgp, admission: none}}
demands:
  web: {source: 'site[65101]', destination: 'site[65102]', rate: 80}
questions:
  now: {type: placement, demands: web}
```

```python
import netlab_model as n

model = n.read_model("site-export.yaml")
plan = n.ask(model, "now").bgp
print(sorted(model.nodes.addresses[row] for row in plan.own_only))
```

```text
['site[65101]', 'site[65102]', 'site[65103]']
```

If plane 65001 loses its link to site 65102, and plane 65002 its link to site 65101, the traffic is lost with `own`. With
`all` it goes through plane 65001, site 65103 and plane 65002.

The policy belongs to the node with the session. If two nodes of an AS have sessions to the same neighbour and one of
them has `own`, the neighbour can still send transit traffic through the other. The language has no policy for a single
neighbour or address. An AS that announces its customers' addresses to its providers, but not those of one provider to
another, can thus be written neither with `all` nor with `own`.

A model in which nodes have `own`, but none of them is in a domain with `routing: bgp`, is refused (`rule-refused`),
because the policy would do nothing. One such node is enough for the whole model, so a rule can cover nodes outside the
domain too, and `own` on a node outside it is then not noticed. A node whose neighbours are all in its own AS can also
have `own`, as can one that loses its sessions in a failure. `all` is accepted everywhere. A study that compares BGP
with another routing therefore puts both values in variables that change together. The same holds for `allowas_in` above
0.

#### What an AS accepts

A router ignores a route whose AS path has the number of its own AS (RFC 4271, section 9.1.2). This check prevents
loops. It also keeps two parts of one AS apart if only other ASes join them, because the way from one part to the other
has the number in its path. Sites that share one AS number are such parts, and so are backbone planes that share one.
Each part has an IGP, iBGP sessions and LSPs of its own.

`allowas_in` on a node says how many times the path of a route may have the number of its own AS for the node to accept
it. The default 0 accepts none, and `allowas_in: 1` joins two sites with one number over the planes between them:

```yaml
# shared-asn.yaml
vars: {accepted: 1}
network:
  nodes:
    S: {asn: 65100, allowas_in: $accepted}
    T: {asn: 65100, allowas_in: $accepted}
    plane: {expand: {vars: [{as: [65001, 65002]}]}, asn: $as}
  links:
    enter: {expand: {vars: [{at: [S, T]}]}, ends: [$at, plane], capacity: 100}
domains:
  wan: {nodes: '**', forwarding: {routing: bgp, admission: none}}
demands:
  web: {source: S, destination: T, rate: 80}
questions:
  now: {type: placement, demands: web}
```

```python
import netlab_model as n

model = n.read_model("shared-asn.yaml")
plan, names = n.ask(model, "now").bgp, model.nodes.addresses
for row, first in plan.part.items():
    print(names[row], plan.asn[row], "in the part of", names[first], "accepts", plan.allowas_in[row])
```

```text
S 65100 in the part of S accepts 1
T 65100 in the part of T accepts 1
plane[65001] 65001 in the part of plane[65001] accepts 0
plane[65002] 65002 in the part of plane[65002] accepts 0
```

Every occurrence of the number counts, next to another or not, and also those that a drain adds. If T has a soft drain
with `as_path_prepend: 2`, its path has the number three times, and S needs `allowas_in: 3` to reach T during the work.
The check is the same for routes from other ASes and over iBGP. Routers call the exception Allowas-in, and RFC 7938,
section 5.2.2, describes it for eBGP sessions of data centres. A limit as a number, its use on iBGP and the default 0
are choices of this language, because the RFCs do not define them.

Planes with one number do not need the field to carry traffic between sites, as no path passes two of them. If the sites
have `ebgp_export: all`, a site can join two planes after failures, and the planes accept such a way only with
`allowas_in: 1`.

The limit belongs to the node that gets the route and holds for all its neighbours, so the node cannot accept its number
from one and refuse it from another. A direct link between nodes of one AS number is always inside the AS: it has the
IGP and iBGP, and neither field concerns it. Give the nodes of a connected part the same limit. If a router inside it
has a lower one, it can lack a route that its neighbours have. A packet without an LSP is lost there, while an LSP
passes through. It can also choose another exit than they do and send packets back, and a static question gives such a
loop no result (`failed`).

A node that refuses the only route to a destination has none, and its traffic is lost as `lost_path`, just as without a
link. NetLab warns of this if it happens without a failure. After a failure, look at the AS numbers on the ways that
remain: one that has the number of the receiving node more often than its limit does not count. The higher the limits
are, the longer BGP can take to settle after a destination is gone, because routes to it can go round between the parts
until their paths are too long.

#### Settled BGP

A static question computes the routes of each failure case and maintenance state anew, and gives the state in which a
time question about the same change comes to rest. No timer is needed. A session over a failed link is gone, and
traffic goes to the exits that remain. If a `down` failure takes one direction of a link inside an AS, the IGP stops
using the whole link. A `drop` failure is not visible to routing, so the routes stay and the data sent that way is lost.

A time question over BGP refuses a link with capacity in one direction only, and a `down` failure of one direction. Give
such a link capacity in both directions or remove it, and select the whole link where its carrier fails. To lose data
while routing messages still pass, let one direction `drop`.

Each router deals out the whole units of a demand over its equal paths in turn, in the address order of the next
routers and then of parallel links. If 161 units go to two equal AS, the one whose router comes first by address gets
81. Another name for that router can thus move one unit of each demand at each split, and if only one of the two has room
for it, one unit more or less is lost. A smaller `resolution` makes the unit smaller.

With [meshes](#meshes) the controller of each AS reads what reaches each entrance for each exit, after the losses on the
way there, and lays its LSPs for that. What one AS loses changes what the next one reads. If the traffic of a priority
crosses the AS in one order, each AS comes to rest after those before it, and only one outcome is possible. Backbone
planes between sites are such a case, as long as no site carries traffic from one plane to another. With
[`ebgp_export: own`](#what-an-as-announces) on the sites none does, whatever fails.

If one demand crosses AS 10 and then AS 20, and another of the same priority AS 20 and then AS 10, the loss of each AS
can change what the LSPs of the other have to carry, and back. The same network, with the same failures, can then come
to rest in different states after different outages, even if nothing is down any more. A static question does not choose
one of them. The case has no result (`failed`), and the message names the meshes and the AS, with one router of each part if
several parts share the number. The other cases keep theirs. A question whose limit needs the case gets no verdict, `max_scale` gives no scale, and a work whose gate asks for
it does not start. Ask a time question for one order of events. A static question still answers if no link on that way
can lose traffic, whichever paths the LSPs take. For each direction of a link of an AS it adds up what all LSPs that can
come to use it may carry. An LSP takes a path of more metric only if each cheaper path has a direction that can be full
by this count. So ASes with rings and demands both ways have an answer as long as the LSPs of least metric fit. Each of
several parallel links is counted as if all LSPs over them were on that one, so a case can be left open although only one
outcome is possible. Two opposite demands of 60 over one link of 100 do have a result, because each fills its own direction.

A case also has no result if the losses on full links do not settle.

A computed static question over BGP is refused (`not-implemented`) with:

| Statement | Instead |
| --- | --- |
| `admission: controlled` on the domain or a mesh | `admission: none` |
| a mesh with `routing: distributed_te` or `traffic_matrix: forecast` | `centralized_te` and `measured` |
| a demand from or to a group with `mode: combine` | `mode: pairwise`, since each pair has paths of its own |
| `exclude` on a demand | a `max_flow` question, or a drain of the element |
| `max_delay` | nothing yet, leave it out |
| `forwarding.from` without a table | the table to replay, or no `from`: BGP computes the paths of each state again |

### Meshes

A mesh is a set of LSPs (a TE mesh group, RFC 4972). It lays `count` LSPs between each head and tail of the demands that
it selects and places their traffic on them.

| Field | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `demands` | selection of demands | refused | those of the domain's demands that the mesh carries; `match` sees the leaves of demand sets with the values they inherit |
| `count` | whole number from 1 to 10000, or `{up_to: <whole number from 1 to 10000>}` | refused | the LSPs between each head and tail: exactly so many, or [as many as they need](#how-a-controller-lays-lsps) up to the limit |
| `routing` | `centralized_te` or `distributed_te` | refused | a controller places the LSPs, or each head computes its own (constrained shortest paths) |
| `admission` | `controlled` or `none` | `controlled` | as in `forwarding` |
| `source_allocation` | `equal` or `optimized` | `optimized` | `centralized_te`: one head for all sources of a flow, or with `equal` one for each source |
| `prefer_headroom` | flag | `false` | `centralized_te`: among paths of equal metric, an LSP takes the one whose links are less used |
| `traffic_matrix`, `headroom` | as in `forwarding` | as in `forwarding` | `centralized_te` |
| `max_metric`, `max_stretch` | whole number of 0 or more, or a ratio from 1 to less than 2^63 | none | `distributed_te` takes one of the two. They limit the metric of an LSP directly or as a multiple of the shortest path metric |
| `min_unreserved_bandwidth` | quantity in the rate unit | 0 | `distributed_te`: a link with less unreserved bandwidth is not used; rounded up to a whole unit |
| `tie_break`, `parallel_edges` | as in `forwarding` | `fewer_hops`, `true` | `distributed_te` |

Heads are the source leaves of a flow and tails its destination leaves, unless the domain routes by `bgp`. Then the LSPs
stay inside each AS. They run between its routers that have an eBGP session or are an end of the mesh's demands, and BGP
chooses at each AS where the traffic enters and leaves it. If two data centers are joined by three backbones, each with
an AS number of its own, a demand between them therefore has `count` LSPs in each backbone and none from data center to
data center. See [settled BGP](#settled-bgp) and [tunnels in time](#which-tunnels-a-flow-takes).

Demands with the same head and tail in one mesh share its LSPs, while each keeps its own claim when their priority is
shared out (part 9). The shared LSPs obey the restrictions of all these demands together, so an element that one of them
excludes is closed to all. Demands that need different paths belong in different meshes. All demands of a mesh must have
the same priority. Answers name a mesh `<domain>/<mesh>` and give its loads and losses.

#### How a controller lays LSPs

A controller lays the LSPs of all `centralized_te` meshes of one priority together, one LSP at a time. It goes in
rounds: in each round, every pair of a head and a tail lays its next LSP, in the order of the mesh addresses, then the
heads, then the tails. Each LSP is laid for an equal share of what the pair offers, in whole units of `resolution`. If
not everything fits, the offers are first [cut to shares of the room](#when-not-everything-fits).

1. It takes the path with the least metric on which every link still has this share free.
2. If no path has it, the LSP is laid with the largest bandwidth that one path still has. If nothing is free on any path,
   the LSP is down.
3. What the LSP is planned with is subtracted from each link of its path before the next LSP is laid.

An LSP is not moved later in the same placement. If several paths have the least metric, the one with fewer links is
taken, then the first in address order; with `prefer_headroom`, first the one whose links are less used with this LSP,
as the sum of their used shares. A pair that offers nothing has its LSPs on the paths of least metric, and they take
nothing.

With `count: {up_to: N}`, the controller chooses the count for each pair. All pairs start with one LSP. As long as some
share does not fit, the pairs that miss bandwidth get one more LSP each and everything is laid again. When these pairs
are at their limits, the ones that use the links in their way get one more instead. Of all layouts tried, the controller
takes the one that plans the most bandwidth in total, and of these the one with the fewest LSPs. The last layout is thus
not always the one in use, and a pair can have more LSPs than its own demand needs because a neighbour needed room. If
the controller has to share the room, it does so once, and looks for the counts with the same shares.

While directions are drained with [`last_resort`](#drains), an LSP takes the path with the fewest of them, before
the metric decides. With `up_to`, a pair whose LSPs are planned on drained directions also gets one more LSP. Of the
layouts that plan the most, the controller then takes the one that plans the least on drained directions, and only of
these the one with the fewest LSPs. If some share still does not fit, everything is also laid as if nothing were
drained, and that result is used if it plans more in total.

What the LSPs are planned with decides their paths, and not how much each carries. The head divides its traffic equally
over the LSPs that are up, also over one that was planned smaller, and a link loses what exceeds its capacity. The plan
of a mesh in the answer ([`PairPlan`](results.md#optional-outputs-of-a-result)) says for each pair how much it asked for,
how much its LSPs are planned with and how many of them are up. A plan below the demand is not itself a loss.
If no LSP of a pair is up, all its traffic is lost.

In the next model, two sources of 8 share a short path of 10, and a longer path has room for another 10:

```yaml
# two-heads.yaml
network:
  nodes: {S1: {}, S2: {}, A: {}, M: {}, T: {}}
  links:
    s1: {ends: [S1, A], capacity: 100, metric: 1}
    s2: {ends: [S2, A], capacity: 100, metric: 1}
    short: {ends: [A, T], capacity: 10, metric: 1}
    long1: {ends: [A, M], capacity: 10, metric: 5}
    long2: {ends: [M, T], capacity: 10, metric: 5}
demands:
  one: {source: S1, destination: T, rate: 8, priority: 0}
  two: {source: S2, destination: T, rate: 8, priority: 0}
domains:
  backbone:
    nodes: '**'
    forwarding: {routing: shortest_paths}
    meshes:
      gold: {demands: [one, two], routing: centralized_te, count: 8}
questions:
  fit: {type: placement, demands: [one, two]}
```

```python
from netlab_model import ask, attach, read_model
from ngraph import Outputs
from ngraph.frontend import run

model = read_model("two-heads.yaml")
request = ask(model, "fit")
study = attach(model, request, run(request, outputs=Outputs(loads=True))).studies[0]
print(dict(zip(model.demands.address(request.demands.rows), study.value("delivered", 0), strict=True)))
print({row.link: row.value for row in study.load_rows(0, request.network.link_rows) if row.value})
```

```text
{'one': 8, 'two': 8}
{'long1': 6, 'long2': 6, 's1': 8, 's2': 8, 'short': 10}
```

Each LSP is laid for 1. The two heads take turns, so five LSPs of each fill the short path, and the other three of each
take the longer one.

#### When not everything fits

If the LSPs cannot hold all that is asked, the turns alone would give the room to whoever comes first by address. So the
controller shares the room before it lays an LSP, among all demands of the priority in its `centralized_te` meshes. All
of them grow together, each in proportion to what it asks, on the cheapest path that is still open. Of the paths from a
head to a tail with one metric, those with the fewest links are used, and each node on them divides equally over its next
links. A full link closes for all, and those that used it go on over their next path. A demand ends when it has all that
it asks for or no path is left. The LSPs are then laid for these shares by the rules above.

For example, two demands of 10 and 20 cross one link of 15. Their shares are 5 and 10, whatever they are called and
whatever the `count` is.

The shares do not say what arrives. With `admission: controlled`, each demand is first admitted up to its share, and what
is then left goes out [in turns](#sharing-within-a-priority). With `admission: none`, the heads send all their traffic
over the LSPs, and a full link divides what arrives at it.

The address still decides what cannot be divided. It can move one unit of a demand's share in all and one at each of its
tails, and it says which of two LSPs is laid first. An LSP is whole, so with few LSPs this order can [change the
delivery](limits.md#routing-and-demands) by much more than a unit.

The controller does not look ahead, and it does not try other shares because they would deliver more. Let P go to T1 at a
low metric or to T2 at a high one, and Q only to T1, with 10 each and links of 10. P and Q share the link to T1, and the
shares are 10 and 5. If P left the link to Q, both could have 10.

#### How demands share the LSPs

The LSPs of a mesh from a head to a tail are numbered from 0, and they share the traffic equally, whatever paths they
take. Traffic is counted in whole units of `resolution`. All units that enter these LSPs form one sequence, demand after
demand in the order of their addresses and leaves, and unit `x` takes the LSP at position `x mod n` of the `n` that the
head uses. The loads of two LSPs thus differ by at most one unit, however many demands share them. When the head stops
using an LSP, the others close up in the order of their numbers and the units are shared again.

For example, two demands of one unit each share two LSPs. The first takes LSP 0 and the second LSP 1. If the head stops
using LSP 0, both take LSP 1.

#### Several tails in one demand

With `mode: combine`, a mesh divides what a head sends over the tails before the LSPs are laid. The paths of least metric
come first, to whichever tail they lead. Tails with paths of one metric get equal shares, as a router gives equal shares
to its next hops, and the units left over go to the first tails in address order. Capacity only limits how much a tail
gets: when the paths of one metric are full, the next metric follows. While directions are drained with `last_resort`,
the ways that avoid them come before the metric ([with few LSPs](limits.md#routing-and-demands) not always as far as
possible). What fits on no path is not planned. With `admission: none` the head still sends it, divided over the tails in
proportion to the whole units of their shares: over links of 2 and 6, a demand of 16 sends 4 and 12. If no tail has a
whole unit, it is divided equally over those that had room, or over all if none had.

Suppose head A has a link of 100 and metric 1 to M and one of metric 1000 to Z. Of 80, all go to M. Of 150, M gets 100
and Z 50. If both links have metric 1, each tail gets 40 of 80, whatever the tails are called.

In a `centralized_te` mesh, the demand grows [together with all others](#when-not-everything-fits) of its priority. Suppose
S has a link of 12 and metric 1 to A and one of 12 and metric 3 to B. P sends 12 to A or B, and Q sends 12 to A. Both grow
to 6 on the link to A. Then it is full, and P goes on to B for its other 6. With `admission: controlled`, each demand first
gets its share to each tail, so P has 12 and Q has 6. With `none`, 6 units of P and 12 of Q arrive at the link to A, which
carries 4 and 8 of them, so P has 10 and Q has 8.

In a `distributed_te` mesh, the room to each tail is counted as if it had [shared links
alone](limits.md#routing-and-demands). Each unit is then admitted on the cheapest way still open (part 9), and a tie goes to
the first tail by address.

### Priorities

Demands are placed in the order of their priority, lower numbers first, each priority on what the earlier ones have
left. Meshes and forwarding take part in the same order. Bandwidth pools per class (DS-TE, RFC 4124) are not modelled.

LSPs of `centralized_te` reserve nothing. A controller [lays them](#how-a-controller-lays-lsps) on the capacity that the
plans of earlier meshes and the traffic beside the meshes leave. What an earlier mesh was planned with thus stays taken
even if it does not carry it, for example because admission refused a part. Meshes of one priority with
`traffic_matrix: forecast` are laid before the others, which get what is left.

LSPs of `distributed_te` reserve bandwidth. The meshes are planned in the order of their addresses, and each LSP first
asks for its equal share of the demand. If that does not fit, it is planned with a smaller one. The LSPs that are up then
share the actual traffic equally, and each reserves what it carries. With `admission: none`, an LSP always asks for its
full share. One that gets no path carries nothing.

Published algorithms differ in what they do with a share that fits on no path. That of EBB, a backbone with a central
controller (SIGCOMM 2023), leaves the path of such an LSP empty, so a small shortage can cost the whole share. Here the
LSP is planned smaller and carries traffic.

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
because traffic must stay when there is no other way out, and it shows as loss when the element goes down. Below a mesh
the prepend moves the exit that BGP chooses, and the controller then lays LSPs to the new one. A drained link inside an
AS needs only the metric. A computed question about a mesh of another domain, one without BGP, is refused if one of its
states needs a prepend.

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
`resolution: 1`, two groups with the values 2 and 10 get 6 and 5 of 11 units. When a router splits traffic equally, the
extra units go to the first next hops in address order, and on parallel links to the first links.

Traffic without a path is lost. It is excused only if an end of the demand is itself down
([separate networks](#demands-in-separate-networks) have a rule of their own). With `pairwise`, a source or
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

With `admission: none`, all requests are sent at once. On a full link, each pair of a `pairwise` demand competes for
capacity as a demand of its own. Exact ties at the same priority go by demand address, then by pair order.
With `combine`, each branch competes separately and shares the capacity it gets among its sources by the same rule.
Within a priority, each unit goes to the competitor with the largest ratio of arrivals to one plus the units it has
already been given. Requests of 8 and 4 on a link of 9 keep 6 and 3, and the rest is dropped there.
A pair that sends only one or two units can lose all of them next to a large demand, so take a `resolution` well below
what one pair sends.

Links can lose traffic for each other in a ring: one demand crosses X and then Y, another Y and then X. What X loses
then depends on Y, and the other way round. Such links are settled together, in rounds. The first round starts from
nothing carried, and each one sends all that arrives at the ring again and shares every link of it by what the round
before carried. A result inside a ring is the state that this procedure reaches, and another one may exist. Let links X,
Y and Z of 3, 2 and 1 units carry 3 units over Y, Z, X, 1 over Z, Y, X and 3 over X, Z, Y, with ties decided in this
order. The rounds end where nothing is delivered. If the first demand delivers 1 unit, that state keeps itself as well.

The rounds of some rings alternate between states or do not end in time. The limit is 64 rounds for each full link of the
ring, where links of one capacity that the same traffic crosses one after another count as one. Then the case has a
forwarding failure and its loss is unknown, and a time question is refused. That is no statement about the network: the
rule for whole units has no answer that these rounds reach. It can depend on the order of the demands, though rarely, so
that one order gives a result and another none ([limits](limits.md#routing-and-demands)). The message names the priority and the links,
and in a time question the moment. Another `resolution` can settle it.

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
| Two meshes, no exclusion | 6 | 8 | L 8, ab 6, bc 6 |
| Two meshes, bulk excludes L | 6 | 8 | L 6, ab 8, bc 8 |

The LSPs of the common mesh may use only what every member may use, so users leave L as well. The total stays the same,
and only the loads show the detour. Two meshes have an LSP each. The one of the first mesh takes L, and the one of the
other then finds less than its share there and takes the longer way.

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
unrestricted 6 8 {'L': 8, 'ab': 6, 'bc': 6}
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
| `probability` | number from 0 to 1, or `steady_state` | none | **defining**, in place of `any`. Each element fails independently with this chance or with [the share of time it is in repair](#failure-rates-and-availability) |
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

A record that holds `failures` is a group, and a question that names it asks about each set in it.

### Shared risks and single ports

What a set names fails with all that it contains, and nothing around it fails. The links of a duct are cut together
when a digger hits the duct, while a broken port takes down one link and leaves the others in the duct up. So write what
breaks: the [failure domain](#8-domains-and-routing) for the duct, and the link for the port. A case can have both. Here four
links of 10 lie in two ducts, a digger cuts the western one, and at the same time a port of link `c` fails:

```yaml
# ducts.yaml
network:
  nodes: {A: {}, B: {}}
  links:
    a: {ends: [A, B], capacity: 10}
    b: {ends: [A, B], capacity: 10}
    c: {ends: [A, B], capacity: 10}
    d: {ends: [A, B], capacity: 10}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths}}
  west: {links: [a, b], failure: {}}
  east: {links: [c, d], failure: {}}
failures:
  digger-and-port: {modes: [{weight: 1, failures: [{domains: west}, {links: c}]}]}
  any-duct:
    modes:
      - {weight: 2, failures: [{domains: west}]}
      - {weight: 2, failures: [{domains: east}]}
demands: {d: {source: A, destination: B, rate: 20}}
questions: {fit: {type: placement, demands: d, failures: [digger-and-port, any-duct]}}
```

```python
from netlab_model import ask, read_model

model = read_model("ducts.yaml")
for study in ask(model, "fit").studies:
    for case, chance in enumerate(study.cases.chances):
        print(study.name, chance, model.links.address(study.cases.links.targets_at(case)))
```

```text
digger-and-port 0 []
digger-and-port 1 ['a', 'b', 'c']
any-duct 0 []
any-duct 1/2 ['a', 'b']
any-duct 1/2 ['c', 'd']
```

Link `d` is all that is left in the first study, though `c` lies in the same duct. The second study asks what happens
if one link is hit and its whole duct goes with it. In general this takes a mode for each link. Its weight is the
`weight_by` value of the link, or 1 if all links are equally likely to be hit, and it fails the ducts that hold the
link, or the link alone if no duct does. Modes with the same failures can be written as one with the sum of their
weights, so here the weight of a duct is its number of links. Equal weights ask about ducts that are equally likely to
be hit, whatever they hold, and `{domains: [west, east], any: 1}` says the same in one line.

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
  each element of positive weight. Each logarithm and the difference are rounded to 50 significant digits, so a draw is the
  same on every machine, and a tie keeps the order of the pool.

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
element, nor a chain and one of its segments at a rate. With 20 independent elements whose chances are strictly
between 0 and 1, the 2^20 outcomes exceed the limit of one million. Use `iterations` and `seed` for studies over
that limit.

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

A question says what to compute. `ask(model, name)` builds the request for one of them, and a solver answers it:

| `type` | Asks | Solver |
| --- | --- | --- |
| `placement` | how much of each demand is delivered and lost in each case | NetGraph, also for a recorded table (part 15) |
| `max_flow` | the largest flow from `source` to `destination` in each case | NetGraph |
| `max_scale` | the largest factor by which the demands can grow and still fit | NetGraph |
| `loss_over_time` | the traffic lost, the downtime of demands and the progress of work during a run | NetLab-Sim (part 19) |

`ngraph run MODEL` answers the static questions of a model, and [Python code](results.md#asking-a-question) can pass a
request to the solver itself. A record that holds `questions` is a group, whose questions are asked one by one.

Cost and power need no question. `model_cost(model)` computes them (part 13), and `ngraph inspect MODEL` prints them
with the statistics of the network. Paths are read from a placement. To see how much a flow depends on each link, ask a
`max_flow` over a failure set that fails each link alone.

### Question fields

A field that the type of the question does not take is refused.

| Field | Value | Unwritten | Types | Notes |
| --- | --- | --- | --- | --- |
| `type` | `placement`, `max_flow`, `max_scale` or `loss_over_time` | refused | all | **defining** |
| `demands` | selection of demands | refused | all except `max_flow` | `'**'` takes all; the selection must find a demand, which may have rate 0 |
| `source`, `destination` | selection of nodes, which can have `group_by: <field>` | refused | `max_flow` | their leaves |
| `mode` | `combine` or `pairwise` | refused where an end has several leaves | `max_flow` | one answer for the pooled ends of each branch, or one for each pair of leaves |
| `group_mode` | `per_group` or `group_pairwise` | refused where both ends are grouped | `max_flow` | only where both ends are grouped |
| `exclude` | a capture target or a list of them | nothing | `max_flow` | the same in all cases and for all pairs |
| `at` | time | refused if the demand changes with time | `placement`, `max_scale` | the instant that the question asks about ([demand profiles](#demand-profiles)) |
| `failures` | name or list of names of failure sets, policies or groups | the healthy case only | all | each set or policy makes a study. A group includes the failure records it holds (part 10) |
| `iterations`, `seed` | positive whole number, nonnegative whole number | an exact study | all | both together, for draws of `failures`, `random_failures` or [demand](#uncertain-demand) |
| `maintenance` | list of names of plans, or a map from a name to `{any: 1}` | none | all | states of a static question (below), timed tasks of a time question (part 19) |
| `forwarding` | `{from: <question>}`, `{table: <result>}` or `{table: [<results>]}` | computed for each case | `placement` | the forwarding that carries the traffic. With a table, `domain` can map sources to their routing domains (part 15) |
| `scale` | positive number, or the name of a `max_scale` question | 1 | `placement` | multiplies the scaled rates of the demands (below) |
| `max_loss`, `max_loss_ratio`, `max_excused`, `max_utilization` | limits | no bound | `placement` | part 12 |
| `max_delay`, `delay_percentile` | limits | no bound; 100 | `placement` | [delay bound](#delay-bound) |
| `resolution` | positive number | refused | `max_scale` | the step of the answer |
| `up_to` | whole multiple of `resolution` | no bound | `max_scale` | the largest factor that is tried |
| `horizon` | positive time | refused | `loss_over_time` | end of the run |
| `quiet_time` | time of 0 or more, less than `horizon` | 0 | `loss_over_time` | how long a run must be without events to count as settled (part 19) |
| `finish_by` | time above 0, up to `horizon` | no deadline | `loss_over_time` with `maintenance` or `campaigns` | when every task and campaign must be over; the answer gives the share of runs that met it ([maintenance in time](#maintenance-in-time)) |
| `controller_phase` | `worst`, `mean` or a positive time of at most the period of the controller | `worst` | `loss_over_time` | when the controller reads for the first time: after a whole period, half of one, or the time written ([tunnels in time](#tunnels-in-time)) |
| `outages` | list of `{failures, start, end, notice}` | none | `loss_over_time` | failures at fixed times, each with one outcome (part 19). `notice` is [how long ahead the outage is announced](#announced-outages); [failures by value](#failures-that-follow-a-value) also have `while`, `after` and `time_to_repair` |
| `random_failures` | selection of elements | none | `loss_over_time` | failures at random times; needs `iterations` and `seed` |
| `campaigns` | list of names of campaigns | none | `loss_over_time` | the [campaigns](#campaigns) that run |

The derived column is `is_group`.

### Maximum flow

`max_flow` asks for the capacity of the network between its ends: the largest flow that the links of the case can carry
if it may be split freely. If several flows are that large, the one with the lowest metrics is placed. The question
reads `transit` (part 8) but not `forwarding` or `meshes`, so it needs no routing domain. What a particular routing
carries is the subject of a placement. `exclude` takes the [same items as on a
demand](#keeping-traffic-off-named-paths), unites what rules add and must not name an end of the flow.

With `combine`, the sources form one pool and the destinations another, and the pools must not overlap. With `pairwise`,
each ordered pair of leaves is answered by itself with the whole capacity of the case, and a leaf to itself gives 0.

Leaves can be grouped as in part 9. If one end is grouped, each of its groups is a branch to all leaves of the other
end. If both are, `per_group` pairs the groups with the same value, and `group_pairwise` every ordered pair of groups
with different values. A leaf without the field is refused, and so is a grouping without a branch. The answers follow
the order of the groups and then of the addresses.

### Largest scale

A `max_scale` question multiplies all demands by a common factor and asks for the largest one at which a placement
delivers every share that is not excused. Factors are the whole multiples of `resolution`, up to `up_to`. If the demands
fit up to 1.3 and `resolution` is 0.25, the answer is 5/4. Rates are multiplied by their own scale and by the factor,
and rounded up once to whole units (part 16).

With `failures` or `maintenance`, the answer is the least factor of the cases that count: the starting case of every
state and every failure case with a chance above zero, or drawn at least once. Each study has the factors of its own
cases.

- If no positive multiple fits in a case, the answer has no scale, and a placement that reads it is refused.
- A case in which every multiple fits, for example because all demands are excused, does not limit the answer. If this
  is true of all cases and there is no `up_to`, the question is refused with the advice to write one.
- A case that excuses some of the demands asks for less, so its factor can be larger than without the failure. The
  answer says for each case how much is excused.
- The factor is the largest that fits, which does not mean that all smaller ones do. Where routing or admission depend
  on the volume, a smaller factor can fail.
- If all next hops of a router have the weight 0, a coarse resolution can hide the traffic that would be lost there.
  Check the answer with `units.resolution: auto`.

### Demands in separate networks

Traffic does not move between networks that no link joins. If a router fails, a demand that ends there is excused, and a
demand in another network carries no more than before. That is right for two separate sites, but not for the planes of a
backbone that carry the same traffic: there the traffic of a failed plane would enter another one.

A question is therefore refused (`invalid-question`) if its demands with traffic lie inside two or more such networks,
and a failure or work of the question can take down or drain all sources or all destinations of one of them. A demand
has traffic if its rate times all its scales can be above zero at a time that the question reads. What a failure set can
pick decides and not what is drawn, so the outcome does not depend on `seed`. Failures of links and of routers on the
way are answered.

- If the networks carry the same traffic, write the sites as nodes with links into each plane, and one demand from site
  to site. One routing domain with a mesh under `prefer_headroom` then stands for one controller over all planes. With
  a controller for each plane, give each site and plane an AS ([settled BGP](#settled-bgp)).
- If they are separate, ask about each in its own question. The largest scale of all is the smallest of the answers.
- If a placement is to judge them together, write [`max_excused`](#12-bounds-and-the-verdict). Any such limit lets the
  question through, also one for other demands, since its author knows of excused traffic. Only the demands that it names
  are judged by it. The answer says what was excused of the others.

A plane that loses its only path between two sites shows a loss in this form, although its routers are up. With an AS
for each plane the site then sends the traffic into another plane.

### Scaled placements

`scale: 1.25` on a placement asks for 25% more traffic. `scale: most` uses the factor of the `max_scale` question
`most`, whose answer `ask` receives as `answers=`, and `ngraph run` solves the questions in the right order. The
placement then works in the units of that answer, so another fixed `resolution` is refused.

The offered amount is the rate times the scales of the demand and all its sets times the scale of the placement. To
combine a number with the factor of a question, write the number on a demand set. To offer nothing, write `scale: 0` on
the demand or its set, since the scale of a question must be positive. A `combine` branch with several leaves at an end
under `admission: none` accepts only a number.

### Maintenance in a question

A question that names maintenance is asked in every state of the plans (part 10). A state sets drains and takes elements
down in every case, the case without failures included, and the failures of the question come on top. A name in the list
takes every set of tasks that the domains allow, and a list of names every such set of all their tasks together.
`{upgrade: {any: 1}}` takes each task alone, whatever the limits, and a map can name several plans.

States have no chances, so no reading averages over them, and each one counts in a verdict (part 12). The chances of a
study are those of its failures within its state. With `iterations` and `seed`, the failures are drawn, the same in
every state, and the verdict is about all states and the cases drawn. An answer names the state of each study.

### Forwarding in a question

How traffic is routed belongs to the network (part 8). The `forwarding` of a placement only says which forwarding
carries the traffic in its cases:

- If it is not written, routing is computed for each case.
- `{from: q}` solves the placement `q` for the starting state, without the failures, and sends the traffic of each case
  over that forwarding. This shows what happens before routing reacts, when only `local_repair` and `switchover` help
  (part 4). The drains are those of the referring question. `q` can compute its forwarding or use a recorded table, must
  select the same demands with the same scale and units, and has no `failures`, `maintenance` or `from` of its own.
  Otherwise the question is refused (`invalid-question`). An answer already stored for `q` is not used.
- `{table: <result>}` uses a recorded table, and `{table: [<results>]}` picks one for each case (part 15).

### What an answer keeps

An answer has the values that it needs and the evidence for its verdict. Loads by direction, mesh or flow, drops by link
and a minimum cut are kept if the run asks for them with `run(request, outputs=...)` or the corresponding option of
`ngraph run`. This never changes a value.

### Examples

The first model asks for two maximum flows and for the largest scale of a demand, which a placement then uses:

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

`ngraph run questions.yaml` solves `most` before `scaled`. The links `bd` and `ac` limit both flows to 7. `most` is 3,
because `ad` is split equally over its two paths and the one through `ac` carries 3, so 6 in all. With one link down,
one path remains, which carries 3 without `ab` or `bd` and 4 without `ac` or `cd`. `worst` is therefore 3/2.

The second model asks for 25% more traffic, and for maximum flows by site and by rack. The rates are printed in whole
units of 1:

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

A placement can limit how much traffic is lost, how full a link may be and how long traffic may take. Its answer then
has a verdict.

| Field | Value | Notes |
| --- | --- | --- |
| `max_loss` | quantity in the rate unit, or a list of `{demands, limit}` | limits `offered − delivered` in each case, summed over the demands |
| `max_loss_ratio` | number of 0 or more, or a list of `{demands, limit}` | limits the same sum as a share of what is offered; 0.01 is 1%. Holds where nothing is offered |
| `max_excused` | quantity in the rate unit, or a list of `{demands, limit}` | limits the traffic whose source or destination is down |
| `max_utilization` | number of 0 or more | limits the load of each direction as a share of its capacity, for the whole placement. Directions with capacity 0 are left out |
| `max_delay` | time of 0 or more, or a list of `{demands, limit}` | [delay bound](#delay-bound) |
| `delay_percentile` | percentage above 0, up to 100 | 100 if not written; only with `max_delay` |

Traffic whose end is down is neither offered nor lost, so `max_loss: 0` holds even when all servers of a class are down.
Use `max_excused: 0` to catch this. A value equal to its limit meets it. A reading that compares a case with the healthy
network, such as the bandwidth availability (BW and BAC) of NetLab, excuses nothing and counts this traffic as missing.

### Limits by class

A number applies to all demands of the question together. A list gives each selection of demands a limit of its own:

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

`voice` and `web` may lose 1% together, and `bulk` 20%. They take 50 of the capacity of 100, and `bulk` gets the other
50 of its 60. It loses 1/6, so the answer is `held`. `scraps` loses everything but has no limit. If B went down, nothing
would be offered or lost, and only `max_excused` would be violated, with 10 for `voice`.

An entry selects as the question does, and a set stands for its demands. An entry that finds no demand of the question
is refused (`selection-finds-nothing`). Selections may overlap, and each limit is checked. A demand without a written or
inherited `priority` meets no condition on it. Limits do not influence the placement. If one class should get capacity
before another, give it a lower `priority` number (part 9).

### The verdict

A question with a limit is `held` if every case that counts meets every limit, and otherwise `violated`. The cases that
count are the starting case of every maintenance state and every failure case with a chance above zero, or drawn at
least once. Without a limit there is no verdict. To set different limits for the starting state and for failures, ask
two questions.

`violating` lists every violation with the state, the study and the case, the limit and its place in the list (`key`,
counted from 0), the demands or the direction, the value and the limit. For `max_utilization`, it names the fullest
direction of the case. The violations are in the order of the states, studies and cases, and within a case in the order
of the table above. This list is always kept.

If a solver cannot forward the traffic of a case that counts, there is no verdict, and `attach` raises `BoundRefused`
with the state, the study and the case (`engine-refused`).

### Delay bound

`max_delay` requires that traffic arrives over paths with at most a given one-way [propagation
delay](#propagation-delay). With `units: {time: ms}`, `max_delay: [{demands: ac, limit: 10}]` and `delay_percentile: 95`
require that 95% of the offer of `ac` arrive within 10 ms in every case that counts. The same percentile applies to
every entry of the list.

The share is taken of all traffic that is offered, without what is excused, so lost traffic counts as late. If 94 of 100
units arrive in time and 6 are lost, the bound at 95% is violated, with a late share of 3/50 against an allowed 1/20.
With 95 units in time it holds. An entry whose demands offer nothing holds as well.

The model needs a delay for both directions of every forwarding link, also of those that the demands may not use. An
empty list states no bound, except in the question of a [maintenance gate](#maintenance-in-time). `delay_percentile`
without `max_delay` is refused (`presence`). If the solver cannot count the delays of a case that counts, there is no
verdict. [Solver records](results.md#for-solver-front-ends) have the counts and refusals.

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

`any-link` has the healthy case and one for each link. In the healthy network, the equal split over the two links from A
to B admits 8 of the 9. Cutting one of them loses 5 or 3, and cutting `bc` loses all 9, so NetGraph answers `violated`.
`each-swap` drains one link at a time, loses 5 or 3 and holds. `whole-swap` has four states, and in the one that drains
both links all 9 are lost. With the domain `bundle: {links: [ab-small, ab-large], max_unavailable: {links: 1}}` this
state is not allowed, and the question holds.

## 13. Equipment and cost

`model_cost(model)` gives the price and power of the equipment in a model, in total and at every level of the node tree.
It needs neither a question nor a solver.

Equipment is described by records in `components`, which can hold components of their own, such as the fans of a
chassis. The price and power of a component include those of the components it holds.

| Field of a component | Unwritten | Meaning |
| --- | --- | --- |
| `capex` | none | price of one unit |
| `capex_per_length` | none | price per unit of the model's length, in place of `capex`; only on physical elements |
| `power`, `power_max` | none | typical and maximum power of one unit, in watts |

The values are numbers of 0 or more, and other facts go under `attrs`. Write 0 for something that is free or passive,
because a missing fact is not taken as 0. `model_cost` refuses it (`missing-fact`) if the component is installed, and
also the missing length of an element that is priced by length. Elements without equipment add nothing.

Components are installed by the field `hardware`:

- On a node, `{component: C, count: n, default_optic: O}` is its platform. `count` is 1 if not written.
- On a forwarding link, `{component: O, count: n}` gives the optics at each of its ends. A map gives each end its own,
  with the addresses of the ends as keys. An end that the link leaves open gets one `default_optic` of its node, if the
  node has one. A `count` can be a fraction, such as 0.25 for an optic that four links share. With `exclusive: true` the
  row of `installed_equipment` rounds the number to order (`bom_count`) up to a whole one, while price and power use the
  fraction.
- On a physical element, `{component: C}` is the thing itself, such as a fibre.

An optic at a node without a platform is listed in `apart` and is not part of the totals.

`installed_equipment(model)` lists platforms and optics even if they have no price or power. Each row has the node, the
component, the count and, for an optic, the link. In this model, four modules are installed at each member of `b`, and
`a` uses its default at the other end of each link:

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

The next model has prices:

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

Two chassis (80 000), two optics (1 600) and 12 km of fibre (12 000) make 93 600. `site2/spare` has no hardware. With
the model in metres, the same span has a length of 12,000 and a price per length of 1.

## 15. Recorded forwarding tables

A forwarding table that was recorded elsewhere, in a controller, a router or a simulator, can be written under
`results`. A placement that names it sends the traffic along its next hops and computes no routes.

| Field | Value |
| --- | --- |
| `model` | `{digest: 'sha256:...', producer: <text>, captured_at: <time>}`. The digest must be that of `view_digest(model)`, which ties the table to the network and domains on which it was recorded. A timed capture gives its producer and the offset `captured_at` in the run's time unit. Other tables may give just the digest |
| `case` | the state in which it was recorded: `down` for nodes, links and directions, `circuits` for lost circuits, and `drain: {soft: [...], hard: [...]}` for drains. Leave out what does not apply |
| `offers` | the traffic that was offered, if it should replace that of the model: `{q: <quantum>, rows: [{demand, expansion, sources: [{node, units}]}]}` |
| `forwarding` | list of rows (below) |

### Rows

A row has a `node`, a `domain`, a `destination` and exactly one of the following:

- `next_hops`, a list such as `[{link: ab}, {link: ac, weight: 3}]`. Use `{link, from, to}` if the record makes several
  links;
- `hand_to`, the domain that takes over at the same node;
- `action: receive` at the destination, or `action: drop`.

Weights are whole numbers and 1 if not written. Units are given out one at a time, each to the hop with the largest
weight divided by one plus the units that it already has, so the first of the two hops above gets nothing from a single
unit. Ties go by the address of the far node and then of the link. If all weights are 0, the traffic is lost there.

The address of a family binds the row to each of its leaves. Only one row may exist for a node, domain and destination
(`duplicate-key`). A row that traffic reaches must exist, and following the rows must not lead into a loop (`closure`).

### States and offers

Under `down` and `drain`, write the address of a node or link, or a selection if both have that name.
`{links: ab, from: a}` is a direction, with `to` if several links fit, and `{links: fan, ends: [s, a]}` a whole link of
a record that makes several. Circuits are written as `circuits: [{link: ab, carriers: {p: 2}}]`. Failures with the
effect `drop` do not change routing and are not part of the state.

An offer row names a demand, a leaf of it and the sources of that leaf. `expansion` is the number of the leaf within the
demand as in `Study.leaves`, 0 if there is only one. Every leaf and source of the question must appear once, also with 0
units. `q` is the size of a unit in the rate unit, for example `'1/2'`, and has to equal the resolution of the question.

### Replay

`forwarding: {table: <name>}` uses one table for all cases of the question. Without failures in the question, the state
of the table is the case, and with a plan the drains are those of the plan. Otherwise the case changes what the table
can do:

- A hard drain removes the next hops at the drained element. A soft drain does not change an installed table.
- A failure that routers see removes the failed next hop if the node has `local_repair` and another one remains, and
  otherwise the share of that hop is lost. A table has no tunnels, so `switchover` is not used.
- A `drop` loses the share that it hits.

With `controlled` admission of the forwarding or mesh that carries the demand, traffic is admitted once, by what the
table can carry in its own state. Otherwise it is sent as offered, and a full direction is shared as in part 9. The
walks are checked by `ask` and replayed by NetGraph.

`forwarding: {table: [<names>]}` picks a table for each case by its state, including the states of plans. Exactly one
must fit each.

Traffic starts in the routing domain that has a router at its source. If several have one, name the domain for that
source, as in `forwarding: {table: cut, domain: {b: blue}}`. This is needed when a demand has several sources and one of
them also belongs to another domain. A key that is no source of the question is refused.

If a demand has an `exclude`, `ask` follows the rows with positive weights from its sources, whatever fails or is
drained in the question, and refuses the table at a row that sends over an excluded element. This also holds if the
table is read through `forwarding: {from: q}`.

To reuse the tables of a replay answer, call `forwarding_records(answer, names)` with a mapping from each
`(study_index, case_index)` to its table name. The function returns a mapping with a top-level `results` key.
Save it as a results file, read it with `read_results(path)` and pass the result to `ask(model, name, results=...)`.

### Examples

A demand from `s` has destinations grouped by a label, and `t2` has the label that comes first. Leaf 0 is therefore the
one to `t2`, and its offer of 7 goes over `s-t2`:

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

In the second example, a demand of 8 crosses two routing domains. While `p` is down, `b` sends it over `qlink`, which
has a capacity of 4:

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

With controlled admission, the 4 that `qlink` can carry are admitted and 4 are not. With `none`, all 8 are sent over
`sb`, and 4 are dropped at `qlink`. The entries of `loaded` have the link, the sending node, the load and the capacity,
the fullest direction first ([results and outcomes](results.md)).

## 16. Units

`units` gives the units of the whole model. Libraries have none. Nothing is converted, and field names carry no unit, so
all values of a kind are written in the same unit.

| Field of `units` | Value | Unwritten | Notes |
| --- | --- | --- | --- |
| `rate` | `kb/s`, `Mb/s`, `Gb/s` or `Tb/s` | `Gb/s` | rates, capacities and `max_loss` |
| `length` | `m` or `km` | `km` | lengths of elements and in conditions, and the length in `capex_per_length` and `delay_per_length` |
| `time` | `s` or `ms` | `s` | all times, also of answers, and the time in `delay_per_length` |
| `resolution` | `auto`, or a power of two from 2^-32 to 2^32 | `auto` | the whole unit in which NetGraph works, written `q` on this page |
| `precision` | number above 0 and at most 0.5 | 0.001 | how precisely `auto` represents rates and capacities |

A field can take its value from `vars`, as in `units: {length: $distance-unit}`.

### Whole units

NetGraph computes in whole units of `resolution`. Capacities are rounded down to whole units, and amounts that have to
fit are rounded up. A rate is first multiplied by the scales of its demand and the factor of the question and then
rounded once. At `resolution: 1`, a rate of 0.145 at a scale of 100 asks for 15 units, and 0.375 at a scale of 3 for 2.

A positive capacity below one unit is refused, also if it is what a cut of some circuits leaves. Write a finer
`resolution` in that case. `auto` picks one resolution for a question from its rates and capacities. It does not know
what individual failures leave, so if such a cut is refused, write a finer fixed one or a smaller `precision`.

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

The capacity of 2.5 Mb/s counts as 2 units, and of an offer of 3 Mb/s 2 are delivered. With `auto`, the result comes
closer to the written capacity.

### Numbers

A number with a decimal point or an exponent means the shortest decimal that reads back as the same 64-bit value, so
digits beyond that precision have no effect: `0.144999999999999999` is 0.145. This applies to YAML, to mappings for
`build_model` and to conditions passed to `select`. Integers keep all their digits. Sums and remainders are exact, so a
bound of 0.6 holds for a load of 6 on a capacity of 10. A `resolution` such as `5.960464477539063e-08` names the power
of two that equals its 64-bit value, here 2^-24. A float passed to a solver function as an amount keeps its exact binary
value.

## 17. Refusals

A refusal has a rule, a message and, where they are known, the places in the source. These rules come up when a model is
read or a question is asked:

| Rule | What it refuses | What to write |
| --- | --- | --- |
| `type` | a value of the wrong type; a plain value that YAML 1.1 and 1.2 read differently | the type that the field takes; `1000`, `true`, or a quoted text |
| `shape` | a value of the right type with the wrong parts, such as a route with both `nodes` and `links` | the form that the message names |
| `unquoted-date`, `null`, `merge-key`, `duplicate-key`, `invalid-yaml`, `invalid-utf8`, `invalid-tag` | a YAML form with no model value | a quoted date; leave a null key out; write each key once; plain YAML 1.2 |
| `invalid-var` | a named value that reads a variable | a literal value |
| `invalid-name` | a name with a forbidden character, a reserved name (part 2), or a key that is not text | a plain name; quote a number used as a key |
| `unknown-key` | a field the record does not declare | a declared field, or `attrs` for your own data |
| `presence` | a required field that is missing, such as the `capacity` of a forwarding link or the `rate` of a demand | the field |
| `range` | a number or list out of its range | a value in range |
| `name-does-not-resolve` | an address with a step that names no record | the right name; `/` to read from the root |
| `selection-finds-nothing` | a selection that selects nothing | a selection with at least one match, even for `any: all` |
| `names-two`, `wrong-kind` | two elements, or one of another kind, where one is due | one element of the right kind |
| `names-holder` | a holder as the end of a forwarding link, a demand or a question | one of the leaves that the message lists |
| `link-has-no-pair` | a link record whose ends make no pair of different nodes | two different nodes, both leaves for a forwarding link |
| `stated-twice` | one fact stated twice with two values; a definition in two files | one value, in one place |
| `held-by-two`, `end-outside-holder` | a held link inside two links of its holder, or outside all; a held node at a place outside that of its holder | a held link inside one link; a place inside that of the holder |
| `end-outside-carrier`, `broken-chain` | a link whose nodes do not stand at the ends of its carrier; segments with a gap, a branch or a ring | a carrier between the places of both nodes; segments that join up |
| `not-settable` | a rule that sets a defining or derived field, or a field of a recorded result | the field in the record |
| `rule-refused` | a field that this record cannot have, such as the `capacity` of a holder; an `exclude` that names an end of its demand; a written route through an excluded element; `ebgp_export: own` or an `allowas_in` above 0 if no node that has it runs BGP | the form that the message names |
| `cycle` | rules, domains or blueprints that depend on each other in a circle | a value in the record in place of one of the rules, or another structure |
| `unbound-variable`, `binding-not-allowed`, `binding-conflict`, `placeholder`, `invalid-binding` | a variable read where nothing binds it; a bound number used as a stored value; one variable bound twice; a variable building a name | bind it in a key or an `expand`, or define it in `vars`; write the value |
| `invalid-index`, `index-arity`, `invalid-expand`, `duplicate-member`, `count-beside-product` | a counting form whose size does not divide the count; the wrong number of indices; an `expand` with columns that do not pair; two members with one address; `count` beside a product of several columns | a form that fits the family |
| `invalid-condition` | a `match` on a path that cannot be read, or a condition in an unknown form | a declared field, a tag or `forwards` |
| `invalid-holder`, `parameter-boundary` | a record that holds what its kind cannot; the path of a parameter through a nested instance | the record in a kind that can hold it; the `params` of the nested instance |
| `routing-domain-inside` | a routing domain wholly inside another | give it a member of its own |
| `no-forwarding` | the sources of a demand are not in exactly one routing domain, or that domain has neither a mesh for the demand nor a `forwarding` | one routing domain over the sources, with either of them |
| `two-meshes` | a demand that two meshes of its domain select | selections that do not overlap |
| `no-drain-policy` | a drain for which the domains of the element have no policy, or different ones, or one that their routing does not support | the policy on the domains that the message names |
| `missing-fact` | a fact that the question needs and nobody wrote, such as `local_repair` of a node | the fact on the element that the message names |
| `missing-rule` | a form the language has no rule for yet: a reference under a holding key, a selection inside `segments`, a reversed range, a range with variable bounds, a negative `count`, a variable in a parameter's path, among others | the alternative the message names |
| `too-deep` | a value nested more than 100 levels deep in the document | fewer levels |
| `too-large` | a build exceeds its [row limit](limits.md#rows-per-build) | a smaller population or selection, or a larger `max_rows` in the build call |
| `recursive-record` | a mapping for `build_model` that contains itself | a mapping without cycles |
| `not-its-end` | a `from` or a key by direction that is not an end of the link; in a recorded table, a hop sent from outside the domain of the row | an end of the link; a hop sent from that domain |
| `ambiguous-ends` | a value or failure by direction on a holder whose ends do not tell the directions of a held link apart (part 5) | ends that do not overlap, or the held link and its sending end |
| `read-error` | a file that cannot be read | a readable path |
| `invalid-result` | a time result that repeats a key, omits a requested table or contradicts the interval that it covers | one reading for each key, for the covered intervals only |
| `invalid-question`, `selection-kind` | `ask` for a group or for something that is no question; a question that refers to an unsuitable one; [demands in separate networks](#demands-in-separate-networks), an end of which can fail; `select` without the key of a section | the address of one question; one of the forms that the message names; the section key |
| `engine-refused` | an input that the solver refuses | what the message of the solver asks for |
| `does-not-verify`, `no-router`, `no-pair`, `no-local-hop`, `closure` | a recorded table: a model digest that differs; a row at a device where its domain has no router; a link without a routing pair; a member of a family without a link; a missing row or a loop; `duplicate-key`: two rows for one node, domain and destination | a table recorded on this model |

What this release cannot answer is refused by `ask`, with `missing-rule` if the language has no rule for it and with
`not-implemented` if no solver supports it. [Known modelling limits](limits.md) lists what to write instead.

A field that the language does not have is refused where it stands, even if another tool uses that name:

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

A `loss_over_time` question asks what a cut, an outage, random failures or planned work cost while the network reacts.
The run starts from settled forwarding and covers the time from 0 up to but not including `horizon`. NetLab-Sim computes
it. The answers are described under [time answers](results.md#time-answers), and what a solver has to return under
[solver front ends](results.md#for-solver-front-ends).

A run has converged if its last stretch without events is long enough within the time covered, and it is stable from the
start of that stretch. How long is said by `quiet_time`, and with the default 0 any length will do. If the last event is
at 40 s and the horizon at 50 s, the run is stable from 40 s with `quiet_time: 10` and did not converge with 11.

Demands with an `exclude` are refused (`not-implemented`).

### Time facts

These fields say how fast the network reacts and how often it fails. Write them on their elements or set them by rules.
All times are in `units.time`. The controller period must be positive. The other routing timers in this table may be 0.

| Field | Where | From what to what |
| --- | --- | --- |
| `detection_time` | node | from the loss of a link or neighbour until the router notices it |
| `spf_delay` | routing domain | from learning of a change until the new routing table is ready; under `bgp`, the table of the `igp`. With Open/R this is the shortest delay, which doubles with each further publication up to `debounce_max` |
| `decision_delay` | routing domain | under `bgp`, from learning of a change until the new BGP table is ready and its updates are sent |
| `controller_period` | routing domain | between two reads of the network by the controller of the meshes; 30 s if not written |
| `controller_delay` | routing domain | from such a read until the controller sends the new tunnels |
| `fib_update_time` | node | from a new routing table or new tunnels until the whole forwarding table is installed |
| `time_to_failure`, `time_to_repair` | node, link or physical element | from the end of the last failure, or the start of the run, to the next one, and from there to the repair; only for elements that fail at random |

A question is refused if a fact that it needs is missing, with the name of the element or domain.

A failure that ends before it is detected is not noticed. A change that comes while an SPF calculation or an
installation is waiting joins it and does not restart the timer. The first new table starts an installation, and tables
from other sources join it, while the change of a port alone does not start one. Local repair acts as soon as the router
itself detects the failure. Routing never notices a failure with the effect `drop`, and only a [health
policy](#health-policies) reacts to it. A hard drain takes effect at once.

### Faults and random draws

A time question has four sources of failures:

- `failures` applies each case of a set or policy at time zero and keeps it until the horizon. Each record is a study of
  its own.
- `outages` applies failure sets at fixed times. An item names one set, a `start` and, if the outage ends before the
  horizon, an `end`, with `0 <= start < end`. The set must have a single outcome, as `any: all` has, or `any: 2` over
  two elements. It keeps its effect. With `drop`, name the nodes, links or physical elements themselves and not a
  failure domain (`not-implemented`). `notice` says that people [know of the outage beforehand](#announced-outages).
- `outages` can also name sets that [follow a value](#failures-that-follow-a-value) which campaigns change.
- `random_failures` selects elements that fail and are repaired by themselves, for example
  `{links: '**', match: {attrs.kind: long}}`. Each one starts healthy and goes down and up by its `time_to_failure` and
  `time_to_repair`. Other failures do not affect its clock.

All causes that are active at the same time are combined before their consequences are worked out. A failure of a
carrier takes away only the circuits that use it, `down` prevails over `drop`, and a hard drain over a soft one.

`time_to_failure` and `time_to_repair` are written as `{mean: T}` with an optional `distribution`. The mean is above
zero for failures and may be zero for repairs. A physical element can have [a rate](#failure-rates-and-availability) in
place of the mean time to failure.

| Distribution | Parameter | Meaning |
| --- | --- | --- |
| `exponential` (default) | none | constant failure rate of `1 / mean` |
| `constant` | none | always the mean |
| `weibull` | positive `shape` | the scale is the mean divided by Γ(1 + 1/shape). With shape 1 the draws are those of `exponential` |
| `lognormal` | positive `sigma` | standard deviation of the logarithm, whose mean is ln(mean) − sigma²/2 |

A parameter is refused with any other distribution. Repairs that take no time leave the network as it was. Failures
start before the horizon, and a repair that would end after it keeps its length.

`random_failures` needs `iterations` and `seed`. Every element has one stream of random numbers for its failures and one
for its repairs, so selecting another element does not change the failures of the first, and another law for repairs
does not change how long it works between them. Equal cases are not combined, and each has its own runs. The control run
has no random failures and does not count. Fixed outages and maintenance are the same in every run.

A process whose durations are partly constant is computed with exact constants, and a purely random one in 64-bit
numbers. Times must stay finite, and a positive duration must move the time forward.

A link that fails every 100 s and takes 10 s to repair goes down twice in 250 s:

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

The next failure would start at 320 s, after the horizon.

### Tunnels in time

A time question can use the `centralized_te` meshes of one domain. A controller places their LSPs and places them again
as the network changes. The domain needs a `forwarding` of its own as well, `shortest_paths`, `open_r` or `bgp`. It
routes the demands that no mesh takes, and the meshes depend on it. NetLab-Sim runs meshes with `admission: none` whose
heads have `switchover: false`. Maintenance together with meshes needs Open/R, alone or as the `igp` of BGP, and soft
drains by a metric, under BGP with `as_path_prepend` as well.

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

#### Which tunnels a flow takes

A router first finds the route, and the mesh then uses the LSPs to the router where that route ends. Under `bgp` this is
where the traffic leaves the AS, so a mesh has LSPs between every two routers of an AS that have an eBGP session or are
an end of its demands. For the demands of meshes, that router has a second loopback, which BGP follows through the IGP
and not through the LSPs. Under `shortest_paths` the ends are those of the demand. When LSPs fail, a flow does not
change to another mesh or to the domain's forwarding.

#### When tunnels change

The controller reads the links and metrics that the IGP knows, the traffic that each head sends into each mesh to each
tail, and the traffic beside the meshes that each link carries, by priority. It then lays all LSPs anew, as in a
placement: a mesh gets the capacity that older traffic beside the meshes and the plans of older meshes leave. An LSP
whose path comes out as before stays in place.

With Open/R it uses the newest publication of each router, also across a partition, and the higher cost of the two
directions of a link, with soft drains. A change that has not been published yet is missed. After `controller_delay` the
controller sends the new LSPs. Each head updates its forwarding after `fib_update_time`, once any
[binding SIDs are ready](#work-on-a-router-that-carries-lsps). The next read is one period
after the last. In between, an LSP that fails further along its path loses its share, while a head repairs a failed link
of its own by `local_repair`. A router that has stopped can leave its last publication with the others, because Open/R
publications do not expire in NetLab-Sim.

#### Where the failure falls in the cycle

`controller_phase` is the time from zero to the first read:

| Written | First read | A failure at zero waits for a read |
| --- | --- | --- |
| `worst`, or nothing | after a whole period | the longest: it has just missed a read |
| `mean` | after half a period | the average, if it can happen at any moment of the cycle |
| a time | then | that time |

The words describe the wait of a failure at zero, not of a later one. A read that comes before the IGP knows of the
failure does not help, so a phase shorter than that can lose slightly more than `worst`. The `controller` record of a
run states the phase and, as `mode`, how it was chosen: `worst`, `mean`, or `given` for a number. In the example, a cut
further along a `gold` LSP would last 30 000 + 1000 + 50 ms by default and 15 000 ms less in `middle`.

`mean` gives the loss for the average wait, which is the average loss only if the loss grows in proportion to the wait.
For the average loss, ask with phases spread evenly over the period and average the answers. A question has one phase,
so write `controller_phase: $phase` and set the variable with `with_vars`.

#### Work on a router that carries LSPs

A drain moves an LSP only after a controller read, so a phase `{after: N, effect: down}` can cut LSPs that have
yet to move. For replacement paths of up to six links under Open/R, allow time for the drain to be published, for the
next controller read and for the heads to install their new forwarding. Use the full controller period to cover every phase.

`N >= adjacency_delay + controller_period + controller_delay + fib_update_time`

Use the largest `fib_update_time` of the heads. For a longer replacement path, also allow for the routers along that
path to install their binding SIDs. The head waits for those forwarding entries before it installs the replacement.
If those routers only need to install new forwarding entries, add the largest of their `fib_update_time` values
to the interval. A binding SID may also have to wait for an SPF calculation already in progress.
The drain needs a lower-cost replacement path with enough capacity. Traffic whose source or destination is the router
under maintenance still depends on that router.

Here `R` sends 40 through `P1`, which is drained at 0 and goes down after `wait` seconds. The other path is over `P2`:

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

With `worst`, the read at 30 has the new LSPs in place at 30 + 1 + 0.05 = 31.05, and 40 × (31.05 − 10) = 842 Gb
are lost. `P1` publishes its drain at 1, after `adjacency_delay`. A read at 0.9 misses it and the next one comes at
30.9, so 40 × (31.95 − 10) = 878 Gb are lost. Allowing 1 + 30 + 1 + 0.05 = 32.05 s before taking `P1` down covers
every controller phase in this network.

A [`gate`](#maintenance-in-time) does not replace the rule. It places the LSPs for each state of the work as if the
controller had already finished. With `max_loss: 0` it holds back work without another path but not work with a short
`N`, because it sees neither the LSPs that are still on the router nor a controller that is late. Ask about the demands
of the meshes and the ones that Open/R carries in separate questions.

### Maintenance in time

A time question runs the plans that `maintenance` lists together, starting at zero. Each task needs a `duration`, longer
than the `after` of its last phase. These fields of a plan decide when a task may start:

| Field | Value | Unwritten |
| --- | --- | --- |
| `windows` | list of `{start, end, period}`, in which a whole task must fit. The start must be nonnegative and precede the end. An optional period of at least the window length repeats the window. `{start: 0, end: 3600, period: 86400}` is the first hour of each day in seconds | any time before the horizon |
| `gate` | list of groups of placement questions and of [health policies](#health-policies) that must all hold | nothing to check |
| `require` | `min_up` and `min_passing` as in a health policy, which the element must meet before its task: `{min_up: 100%}` starts no work on an element that is down | nothing to check |
| `max_parallel` | positive whole number of tasks of the plan that can run at once | no limit |
| `order` | list of fields such as `[attrs.rank]`, or `[name]` for the address: who goes first | tasks that compete stop the run |

The `max_unavailable` of domains applies as well. A task waits until other work has really ended and does not count on
its planned end, since work can be interrupted. If a hard and a soft drain meet on one element, the hard one prevails.

Tasks compete when several are ready at the same moment and not all may start, and so do a task and a group of a health
policy. They are tried in rising order of their `order`, which must then be present, different and comparable. Nothing
checks this in advance: a run in which nothing decides between two of them stops as disputed. The place of a plan in the
list does not matter.

`maintenance: {upgrade: {any: 1}}` asks about each task by itself. It starts at zero and stops after its duration
regardless of `order`, `windows`, `gate`, `require`, `max_parallel` or the domain limits.

#### Gates

A gate checks the state that the work would create, with the drain of the task and everything that is already active. A
policy in a gate concerns the groups that the task takes a member of, alone or with the tasks under way, and they must
be healthy regardless of the `for` of the policy. If the gate of a running task fails, the task goes on, but no new one
starts.

A question in a gate must have a limit. A limit of zero, such as `max_loss: [{demands: gold, limit: 0}]`, is allowed,
while an empty list is refused when the model is read, even if nothing uses the plan (`invalid-question`). Add
`max_excused` if work must not go on while an end of the traffic is down, because such traffic is not offered and
`max_loss` does not count it. A group of questions and a policy must not have the same name.

The question is asked on the state of the run, so it cannot have `maintenance`, `forwarding.from` or a `scale` from
another question. The time question is refused if a gate question has one. Its own failures are added to the active
causes and all are worked out together. The cases are therefore numbered by their causes: case 0 is the state alone, and
the others follow in the order in which their causes first appear. Cases with the same effect stay separate. For
example, a link `l3` has one segment with two rails, and
`one-rail: {physical: ['path-a/rail[1]', 'path-a/rail[2]'], any: 1}` takes either rail. By itself, the set has one case
besides the healthy one, with `l3` up. If rail 2 is already down, there are two: rail 1 with chance 1/2, which takes
`l3` down, and rail 2 with chance 1/2, which does not.

In this example, two routers are upgraded one at a time in an hour each night. Each is drained for 10 minutes, reloads
for 20 and stays drained for 5 more. A start requires that one router of the pair stays up all the time:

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
rules:
  - {nodes: '**', set: {fib_update_time: 0}}
domains:
  net:
    nodes: '**'
    spf_delay: 0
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
(AvailabilityLimit(domain='pair', kind='nodes', max_unavailable=1),) (Window(start=0, end=3600, period=86400),) (0,)
0 [] ['R1']
600 ['R1'] []
1800 [] ['R1']
deadline: 90000
two at once: (2,)
R2 is down: ((Breach(bound='min_up', index=0, value=0, limit=1),),)
static: [('R1', 'soft'), ('R1', 'down'), ('R2', 'soft'), ('R2', 'down')]
```

The first night has room for one router only, since 2,100 s of work do not fit into the remaining 1,500 s. The second
starts at 86,400 and ends at 88,500, before the deadline. `finish_by` does not influence the run. The
[answer](results.md#time-answers) gives the share of runs in which all tasks were over by then and the number in which
some were not over at the horizon. With `campaigns` only, each campaign must have finished by the deadline or be
displaced at the end.

### Announced outages

A provider announces that it will cut a link from 5 to 9. `notice: 3` on the outage means that both times are known 3
before the start, here from 2 on, or from 0 if the start is nearer than that. The gate of a plan then takes the outage
into account:

| Written | What a gate knows |
| --- | --- |
| no `notice` | the outage once it has started, like any failure, but never its end |
| `notice: 0` | both times, once the outage starts |
| `notice: 3` | both times, from 3 before the start |
| `notice` without an `end`, or with one at the horizon or later | the start as above, and that no repair comes within the run |

Before a task takes anything down, the gate checks all states from now until the work and its consequences are over,
with the announced starts and ends at their times. It checks only states that the work changes. While the element would
be down anyway, nothing is asked. If an announced end would bring it back and the work still holds it down, the gate is
asked. An announcement does not move or cancel the outage, and it does not end a drain that has begun. Only outages at
fixed times can have a `notice`, so random failures and those that [follow a value](#failures-that-follow-a-value) come
unannounced.

Here link `x` needs 7 s of work, and its neighbour `y` will be cut from 5 to 9. From 7 on the demand is 9:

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

Work from 3 to 10 would leave only `z` from 5 to 9. Its capacity of 6 falls short of demand from 7 to 9.
With `notice: 3` the gate knows this at 3 and holds the work until `y` is back. With `notice: 0` the cut is unknown at 3,
the work starts, and (9 − 6) × 2 = 6 are lost.

### Health policies

A policy under `health` says what must be up or pass traffic in each group that it selects, and what automation does if
not. Every time question uses all the policies of the model.

| Field | Value | Unwritten |
| --- | --- | --- |
| `nodes`, `links` or `domains`, with `match` | the groups: each element that is selected is one | refused |
| `require` | `min_up`, `min_passing` or both | refused |
| `for` | how long a group must be unhealthy before automation acts | 0 |
| `phases` | drains, as in a maintenance plan: a list of `{after, drain}` | unhealthy time is only reported |
| `hold` | how long a group must be healthy before its drain ends | 0 |
| `counts` | list of `failures` and `maintenance`: whose work can make a group unhealthy | both |
| `respect_limits` | domains whose `max_unavailable` a drain has to observe | none |
| `order` | list of fields or `name`, as in a maintenance plan | groups that compete stop the run as disputed |

`min_up` counts the elements that are not down, and `min_passing` those that are neither down nor drop traffic, as a
perfect probe between their ends would find. Consequences are included, so a cut cable also takes down the links on it.
A drain breaks neither limit, so automation does not react to drains, not even to its own.

A limit is a whole number or a share that is rounded up, so 75% of 6 is 5. It counts the element itself, or for a domain
the leaf nodes, forwarding links and physical elements in it. To count something else, write a list such as
`min_up: [{links: '*', limit: 100%}]`. An item selects within the group: the links that a link holds, the links that end
at a node, or what a domain contains. If the selection finds a holder and something in it, only the latter counts. A
holder is up as long as one leaf in it is up. A limit larger than what it counts is refused.

A policy without `respect_limits` drains at once. Its drain still uses the limits that count `health`, so new work has
to wait.

The next network has a bundle of two lines and a router that can drop traffic unnoticed. One line of the bundle is not
enough, so automation moves the traffic off the bundle after 5 s:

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
rules:
  - {nodes: '**', set: {fib_update_time: 0}}
domains:
  net:
    nodes: '**'
    spf_delay: 0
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

A campaign brings a value, such as a software version, to a set of elements in stages. It says what the elements should
have. Maintenance plans do the work, and an element has the new value when its job ends.

| Field | Value | Unwritten |
| --- | --- | --- |
| `select` | selection of nodes, links, physical elements or domains | refused |
| `set` | map of fields to values: attributes such as `{attrs.version: 42}`, and the [`capacity`](#capacity-in-a-campaign) of links | refused |
| `start` | when the first stage begins | refused |
| `stages` | list of stages (below) | refused |
| `healthy` | names of [health policies](#health-policies) that judge the elements with the new values | the campaign is never sick |
| `done` | share of a stage that must have the values and be healthy | 100% |
| `hold` | how long this must last before the next stage | 0 |
| `via` | the plans that do the work; exactly one must cover each element | refused, unless every stage has it |
| `rollback` | `{after, via}`: a campaign that has been sick for `after` is closed, and its elements go back. Needs `healthy` | a sick campaign stands still |

| Field of a stage | Value | Unwritten |
| --- | --- | --- |
| `select`, `first` or `any` | exactly one: named elements, the first ones by `order`, or random ones. `first` and `any` are a number or a share, rounded up | refused |
| `order` | with `first`: list of fields, or `name` for the address, that tell all elements apart | refused with `first` |
| `per` | with `first` or `any`: a field. Each group of equal values gets the number or the share | all elements are one group |
| `weight_by` | with `any`: a field with a number of 0 or more. An element of weight 0 is not picked | equal weights |
| `done`, `hold`, `via`, `rollback` | as for the campaign | those of the campaign |

#### Stages and health

Stages build on each other. Each contains the ones before it and adds elements up to its own size, or none if they
already have more. The next begins once `done` of all elements up to here have had the values and been healthy for
`hold`, which counts anew in each stage. With `hold: 0` several stages can begin at the same moment.

Which elements belong to a stage does not depend on how the work goes. `any` is drawn once in each run, so the question
needs `iterations` and `seed`. Work takes the elements of `first` in its `order`, those of `any` as drawn, and those of
`select` by the `order` of the plan. If that does not decide between two, the run stops as disputed.

An element is unhealthy if it has the values and is in a group of a policy in `healthy` that is broken. The campaign is
sick when more than `1 - done` of its stages so far are unhealthy, and then starts no jobs. Planned work never makes it
sick. It is judged after its last stage too. An element that a later campaign has taken over while unhealthy still
counts for the earlier one.

#### Several campaigns

An element should have the value of the campaign with the latest `start` among those that have reached it and are not
closed. Two campaigns with the same `start` cannot set different values of one field on one element. A later campaign
that takes every element of an earlier one displaces it, and the earlier one opens no more stages. If the later one is
closed, the earlier one counts its `hold` anew. One job brings an element everything that is due on it, if the campaigns
name the same plan. Unless an `order` says otherwise, work for an earlier campaign goes first.

#### Jobs and rollback

What a job installs is decided when it starts, and the job is finished even if the campaign becomes sick. A failure of
the element ends the job, the old value stays, and the element waits again. An element that is down already takes no
second place in `max_unavailable`, and no `gate` is asked about work on an element that a failure keeps down or
dropping. If the repair is not [announced](#announced-outages), nobody knows when it ends, so a gate does not object if
the work keeps the element down longer than the repair would. For example, each of two routers can carry all 12 Gb/s,
and the gate allows no loss. The first is down until second 2, and work on it from second 0 keeps it down until second
10. The second fails for good at second 1. With the work, 108 Gb are lost, and without it 12.

In a gate and in `require`, `min_up` does not count a [failure by value](#failures-that-follow-a-value) if a job that
replaces the value waits and its campaign may start it.

A campaign that has been sick for the `after` of its `rollback` is closed for good, whichever elements were unhealthy in
that time. Choose `after` longer than an ordinary repair. On each element that has its value, or is getting it:

1. If a later campaign has reached the element and is neither sick nor displaced, the element does not go back. The job
   of the later campaign comes next, even if a window, a gate or a limit still holds it.
2. Otherwise the plan of `rollback` restores the last value that the element had from a campaign that is not closed, or
   the one from the start. If the later campaign recovers while the job waits, the job is withdrawn. A job under way is
   finished.
3. If an earlier campaign has a value that the element never had, it installs it afterwards in its usual way, as a
   second job.
4. A restored value belongs again to the campaign that installed it. A value whose installation was interrupted was
   never there.

An element can therefore return to the value of a campaign that is sick but not closed. Without `via`, `rollback` uses
the plans that installed the values.

#### What sees the new values

Most selections are made once, with the values at the start, and keep their elements for the whole run: `select` of
campaigns, stages and plans, the members of domains and with them what `max_unavailable` counts, the groups of health
policies, what `min_up` and `min_passing` count, `random_failures`, and `failures` of the time question itself. So do
`order`, `per` and `weight_by`. The following use the values of the moment:

- the network, for the [capacities](#capacity-in-a-campaign);
- the `match` of a failure set in `outages`, for every field that campaigns set ([failures that follow a
  value](#failures-that-follow-a-value));
- the `match` of a failure set in a question of a `gate`, for capacities only.

A gate does not know which attributes the elements have by the time it asks. A run is therefore refused
(`not-implemented`) if a question of its gates has a failure set that a campaign of the run would change by an
attribute. Only elements that the selection can reach matter. `domains: west` with `match: {nodes.attrs.version: 40}`
reads the nodes in `west`, so a campaign on other nodes does no harm. If one of the nodes in `west` changes its version,
the run is refused even if `west` would be taken either way. The same holds for the `demands` of such a question and of
its limits, if they read a field that these campaigns change on the demands or on their ends. Select by name there, or
by a field that stays.

#### Capacity in a campaign

`set: {capacity: 20}` replaces the capacity of links, for example when faster ports are installed. The value is a number
above zero for both directions, and the link must have had such a number before. A link that already has it needs no
work. The capacity of a holder is the sum of its links, so select those, as in `bun/*`.

The value is the installed capacity, and lost circuits reduce only what the link can carry: a link that went from 10 to
20 and has lost half of its circuits carries 10. A failure set with `match: {capacity: 20}` follows the installed value,
while `weight_by: capacity` uses the capacities at the start of the run. A set that names a bundle itself is refused in
`outages`, since its sum changes. With `**` it takes the links in the bundle.

A question in a gate sees the installed capacities in its network and in the failure sets that it matches. If `x` has 20
now and had 10, `match: {capacity: 20}` takes `x`, and a bundle that holds `x` has the new sum.

Two links of 10 carry a demand of 12. They get 20 one after the other, and each is down for 4 seconds:

```yaml
# faster.yaml
units: {time: s, resolution: 1}
network:
  nodes: {a: {}, b: {}}
  links:
    x: {ends: [a, b], capacity: 10}
    y: {ends: [a, b], capacity: 10}
rules:
  - {nodes: '**', set: {detection_time: 0, fib_update_time: 0}}
domains:
  net: {nodes: '**', spf_delay: 0, forwarding: {routing: shortest_paths, admission: none}}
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

While `x` is down, `y` carries 10 of the 12, and 2 are lost for 4 seconds, 8 Gb in all. While `y` is down, `x` already
has 20 and nothing is lost.

#### Failures that follow a value

A failure set whose `match` reads a field that campaigns set follows the value: `match: {attrs.version: 42}` fails
elements only while they have version 42. Its item in `outages` says when:

| Written | An element with the value fails |
| --- | --- |
| `while: matches` | from the installation until the value changes |
| `while: matches, after: {mean: 3600}` | that long after the installation, until the value changes |
| `after: {mean: 3600}, time_to_repair: {mean: 600}` | that long after the installation, for the time of the repair |
| `while: matches, start: 7200` | from this instant, or from the installation if that is later, until the value changes |
| `start: 7200, end: 9000` | in this interval, if it has the value at 7200 |

`after` is 0 if not written. `after` and `time_to_repair` are laws as for [random failures](#faults-and-random-draws).
After a repair, an element fails again only when a value is installed on it again. Each installation of a value that
matches starts `after` anew, also on an element under repair. If this time runs out during the repair, the element is
down already and there is no second failure.

A set needs `any` or `probability` if more than one element can match during the run. An element can match if the
campaigns can give it all the values that the set reads at the same time, in an order that is possible:

- Campaigns open in the order of `start`, and one that starts at the horizon or later gives nothing. Any job, and any
  stage after the first, can be late.
- One job brings an element all that its plan has to set at that time, also for several campaigns. If one campaign takes
  a link from 10 Gb/s and version 1 to 20 Gb/s and version 2, the link never has 20 Gb/s with version 1. If two
  campaigns with different plans do it, it can.
- A campaign with `rollback` can close, and the element returns to earlier values. Work of a campaign with `healthy` can
  stop while it is sick.

This looks at one element at a time, without asking how long work takes. An element can therefore count although no run
gets that far. If `any: k` picks it, it does not fail in such a run.

Whether a mode of a policy applies is drawn once in each run for each policy and value, and which elements it takes and
how long `after` lasts for each element. The draws do not depend on the plan or on other elements, so two plans with the
same seed meet the same bad releases. Two policies that name one set draw it separately, and so does a mode that names
it twice. A failure belongs to the element and the value. If a version kills an element, installing it again kills the
element again.

In this example a release comes every week. It starts with one random leaf in each hall. One release in twenty is bad
and then kills four leaves in ten:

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

In run 1, each week starts with one leaf of each hall. `first: 60%` adds one, which makes three of five, and the last
stage takes the rest. The leaves of the first stage are finished by 7,200 and stay healthy for three days, so the second
stage begins at 266,400.

In run 18, version 41 is bad for `a2` and `a3`. The number is how many seconds after the installation a leaf dies, and
it stays dead until another version is installed. The second stage gives the version to `a2` at 270,000, and `a2` dies
at 272,278. An hour later the campaign is closed, and `urgent` brings version 40 back to the leaves that had 41.

#### What campaigns do not cover

An installation does not break an element by itself, since a failure belongs to the element and the version. Two
versions side by side do no harm, and damage that depends on the share of new versions cannot be written. The order of
work on layers of a network follows only from stages with `select` or from `start`, and the model does not show the harm
of a wrong order. A stage cannot say "one whole random hall". Name the hall and vary it between questions. For a release
that takes down a whole domain, write a failure set for that domain.

### Reading field rules from Python

`netlab_model.fields()` describes the written field paths of the model language, one `Field` for each path.
Use a path such as `question.max_loss_ratio` to get that description and the
paths within it. List items use `[]` and map values use `*` in a path.
The descriptions give the allowed types and enumeration values, the unit where
specified, and the kinds of questions that accept the field. A constant
`default` is separate from the `derived` rule and the remaining `unwritten`
behavior.

### Inspecting model edits

`references(model, kind, address)` gives the declaration and the uses known to
the model as `Reference` objects, each with a source place and the kind,
address and field of its owner. The language schema identifies names inside
lists, records, map keys and conditions on the selected section.
Relative names read from their holder according to the receiving field.
A `literal` identifies an address written as a value and a `key` identifies a
map key. A `selector` identifies a selection that includes the row. A
`generated` place identifies a contributing statement. An editor can use the
source path to change literal values and keys while preserving surrounding YAML.
For example, `references(model, "nodes", "edge")` can find `edge` in a
link's `ends` list and show that a domain's selector also includes the node.

`references(document, kind, address)` also accepts YAML text or bytes, with
`name` for the source label. The `ReferenceReport` gives declarations and name
tokens even when Model would refuse to build the document. Use a family's
written address, for example `leaf` for `leaf[1]` and the other members. Each entry in `uses` gives
its path and the half-open character span of the name in the decoded scalar or
key, where there is an editable span. Check `certain` before changing a token
and `unread` before applying an edit across the document. `unread` includes
parser errors, unresolved variables and external `add` files. The reader keeps
completed top-level sections when YAML syntax prevents further parsing.

`changes(before, after)` aligns rows by kind and address and returns `Change`
objects for additions, removals and changed field values. It includes a row
for changed unit declarations. Source locations are excluded. For example, an
edit to the capacity of an existing wire keeps its address and yields a change
with the old and new capacity. Compare again after an edit and check the
additions, removals and changed references expected from the edit.

`model_facts(model)` returns the values that `changes` compares as a
`ModelFacts` mapping of kind, address and field. `changes` also accepts these
mappings in place of models. Use them when one model takes part in several
comparisons or when its facts are stored for a later one. Always compare facts
through `changes`: in Python `True == 1`, and `changes` tells them apart. A
stored form has to keep the same differences. Two values must have the same form
exactly when `changes` finds them equal, so `0.5` and `Fraction(1, 2)` are one
value, while the number 1, the text `"1"` and `True` are three. Write both
sides of a comparison in the same form.
