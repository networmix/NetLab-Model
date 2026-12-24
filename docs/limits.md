# Known modelling limits

## Rows per build

A model build makes at most 10,000,000 rows, by default, in each table, in each relation (such as the
ends of all demands or the members of all domains) and in each matrix it uses to resolve a
selection. The same number bounds the combinations of one `expand`. The size is checked before the
rows are made, so a mistyped `count` is refused instead of filling the memory.

Some sizes are upper bounds: links count every combination of their ends, including self-pairs and
repeats, a rule's contribution counts members that are already present, and a selection counts its
longest row for every member. A build close to the limit can therefore be refused although its
finished tables would fit.

A build above the limit raises `Refused` with rule `too-large`. Reduce the population or narrow
its selection, or pass a larger `max_rows` to the [build call](results.md#the-calls).

The limit does not cover the size of a row (its fields and values), the number of diagnostics (routing
domains with equal members report every pair), the rows that all steps of one rule's `expand` select
together, an address that repeats `**`, or selections and questions on a model already built. One count on a built
model is covered: the BGP sessions a question derives, since a full mesh of n routers has n(n-1)/2.

## Other limits

- **Exclusions.** A computed `wcmp_controller` and time questions do not take restricted demands.
  A recorded table under a WCMP domain can replay a restricted demand if its reachable rows respect the exclusion.
  An exclusion names nodes, links and sending directions, not physical carriers or whole domains. To keep off
  links that name a carrier directly, select those links, for example `{links: '**', match: {via: duct-7}}`.
- **Stored model integrity and versions.** The archive checks catch damage
  such as missing members and changed checksums. A deliberate edit that
  still passes those checks can load. A code change that leaves the
  package version, registry and stored schema the same can also load an
  archive prepared by the earlier code. Rebuild from the source when you
  need the current code to recompute the model.
- **Large models written as records.** A stored model keeps each record's places and declarations.
  Writing one record per link can make the archive much larger than the YAML. Loading decodes whole tables.
  Use `count`, `expand` or blocks for repeated structure. For repeated reads, save the model once with
  `save_model` and reopen it with `load_model`.
- **One model file.** Each blueprint or component definition belongs to
  one file. For example, keep `blueprints.B` together in one library.
  A model and a second file cannot supply separate fields of the same
  `network.nodes.n` record for the writer to combine. Put both fields in
  the model file. To add a fact to a particular member, use a family and
  its keyed record or a blueprint and its instance.
- **Changing a blueprint value for one member.** Declare the field as a
  blueprint parameter, for example `Leaf: {params: {hardware.component: X}}`.
  With `leaf: {count: 4, blueprint: Leaf}`, give that parameter a member value
  with `'leaf[3]': {params: {hardware.component: Y}}`.
  If the family itself gives the parameter, move that value to the
  blueprint's default and give the member its own.
- **Changing a family value with a rule.** The rule's `set` must agree with
  each member's value. Write the new value in the keyed record or leave the
  field off the family and use one rule for each value.
- **Reading written text with its libraries.** If you save
  `write_model(read_model("m.yaml", libraries=["lib.yaml"]))` as `w.yaml`,
  reading it with `lib.yaml` again is refused with `stated-twice` on the
  repeated definitions. Read `w.yaml` alone. It contains the definitions.
  An empty library such as `components: {}` adds no definitions and can
  be supplied again.
- **A dotted leaf chooses its own alternative.** The model reads each
  dotted key as a separate statement. For example,
  `forwarding.domain: {n: D}` beside `forwarding: {table: T}` or
  `forwarding.table: T` is refused with `unknown-key` at `domain` in
  either order. Write one map, `forwarding: {table: T, domain: {n: D}}`.
- **Address spellings inside a blueprint shared by different kinds.** For
  example, a node and a link may both take
  `B: {hardware: {component: 'o[01]'}}`. Changing that nested address to
  `o[1]` can make the models compare unequal even when their tables agree.
  Use one spelling.
- **Relative and absolute spellings of a grouped column.** If blueprint
  `B` under a holder gives an expansion column `physical: p` and its
  instance `H/d` gives `physical: /p`, the two expansions can be refused
  even when both name the same physical record. Write the column once.
- **Dotted keys in tags.** `attrs: {peers: {'10.0.0.1': {asn: 65001}}}`
  reads as nested maps. Put the address in a value, for example
  `attrs: {peers: [{address: '10.0.0.1', asn: 65001}]}`.
- **Crossed rules on a link record.** A chain of rules that returns to a field
  it already reads on one member of a link record forms a cycle, even if the
  rules select different links of that member. Write the links as separate
  records, or as separate members of a counted or expanded family.
- **Long chains of dependent rules.** Each step can rebuild intermediate
  tables when it feeds the next conditional end. State fixed values in
  the records or name the ends directly where their addresses are known.
- **A default where a tag is unset.** A rule that tests a tag and sets it,
  such as `{nodes: '**', match: {attrs.role: {exists: false}}, set: {attrs.role: leaf}}`,
  reads what it writes and is refused as a cycle. Write the default in the
  record or the blueprint, or select by another tag.
- **Many tag keys on one population.** When many rules each add a tag to the same elements,
  the model must merge their assignments. Write those tags together in the records.
- **Rule targets.** Rules select model elements. Put a fact shared by a
  blueprint's instances in the blueprint. Put a note on a result in the
  document its producer writes. A rule cannot select another rule or a blueprint.
- **Grouped coordinates.** Spell each grouped value one way. For example, use
  either the number `2` or the name `'02'` consistently, since both name
  the same member. Write a grouped expansion once, or repeat the same
  selection and columns in the same order.
- **Grouping a whole section.** A grouped family whose column selects
  `"**"` in its own section reads its own members and forms a cycle.
  Name the source family in the grouped column, such as
  `{nodes: seed, group_by: attrs.zone}`.
- **Hardware on identically written link ends.** A link whose ends name one family twice (`ends: [x, x]`, `x` a
  family) with a by-end `hardware: {x: {component: O}}` is refused `type`: a by-end map needs two distinct
  written end names. Write one hardware specification for both ends, `hardware: {component: O}`. A link with one
  node at both ends (`ends: [sw, sw]`) is refused in every form: `link-has-no-pair` without hardware or with one
  specification, `type` with a by-end map.
- **Missing demand priorities.** If a selected demand has a priority,
  `ask` reports every selected demand without one. Give each demand a
  priority directly or on its set, or omit priorities from all selected
  demands and their sets. Lower priority numbers go first. Demands at the same priority
  [share capacity](language.md#9-demands).
- **Grouped ends.** A retained leaf must have the grouping label. Use a mode when either end has several
  leaves. One grouped end makes a branch per group. Only two grouped ends take `group_mode`.
- **A searched scale on pooled uncontrolled traffic.** If a `combine` branch still has several leaves at one
  end after grouping and uses `admission: none`, its placement cannot read a `max_scale` answer. It gives `Refused` (`not-implemented`).
  Write a literal scale or use controlled admission.
- **Overlapping pooled ends.** A leaf to itself is discarded. Use disjoint ends for a pooled branch.
- **Split order.** NetGraph follows the order of the model's demand tree.
  When an equal split leaves whole units over, the first children in that
  order get one extra unit each.
- **The order of an equal split at a router.** For equal-cost shortest paths, the first next hops
  in model address order receive the extra units. Numeric indices sort numerically, so `hop[2]` comes
  before `hop[10]`. Parallel links to the same next hop follow model link order.
- **Ingress keys in a replay.** Give ingress domains for addresses that
  name a source of the question's pairs. A key that names no source is
  refused at that key.
- **Utilization at the chosen quantum.** A placement question's `max_utilization` compares the fullest
  direction's load and capacity in each case in whole units of the result's quantum. The exact capacity
  rounds down once. Directions with exactly zero capacity are not compared. A positive capacity below one unit
  is refused, whether written on a link or left by a failure. For example, 0.9 is refused at `resolution: 1`.
  At `resolution: 1`, a capacity of 9.6 counts as 9 units
  and one of 7.2 as 7. A load of 9 breaks `max_utilization: 0.9` on the first,
  and a load of 7 breaks `max_utilization: 0.98` on the second. Choose a finer
  `resolution` to judge closer to the declared capacity.
- **Size of exact failure studies.** `ask` counts a study's outcomes before
  building its cases. Above one million outcomes it reports
  `Refused` (`not-implemented`). Write `iterations` and `seed` for a drawn
  study and inspect its cases in `ask(model, question).studies`. A set certain to
  fail all of its pool or none of it counts as one outcome.
- **Cost of placing failures.** NetGraph prepares the network once per
  placement request and evaluates the cases on that preparation, including
  cases that reduce a link's capacity. Each question creates
  its own request. Larger studies still take more work to build and evaluate.
- **A device located only at a patch panel's room.** A study that fails the
  patch panel can give `Refused` (`missing-rule`) for a device located only at
  the room. Give the device its own finer `location` inside the room and
  outside the patch panel.
- **Excused demand shares.** A pair or a group's branch whose own source or
  target leaves all failed is excused. For two sources offering 5 each, a
  failed source gives 5 excused and 5 offered. Read both quantities with `Study.value` for that case.
- **A link named in an explicit model.** Use the record address, with both concrete ends when
  the record makes several wires. A support names the sending end. An ordered route or a forwarding
  group takes the sending end from its walk or router. Display text and position-based NetGraph
  labels are not link addresses. See [naming a link](language.md#4-nodes-and-links).
- **Loss bounds over several demands.** Two demands losing 3 each exceed a scalar bound of 5.
  Write a list of `{demands, limit}` to bound them separately without changing their placement.

- **Failure records with other input faults.** The reader checks study and
  mode references after the model's other declarations resolve. Fix the
  reported faults and read the model again to check those references.
- **Empty failure pools.** Every pick needs a nonempty pool, even `any: all` or `probability: 0`.
  Select enough elements for the requested count. Omit the failure set if there is nothing to fail.
- **A blueprint's `ends` and its instance's.** An instance may restate its blueprint's `ends` in any order or
  spelling (`wire: {blueprint: Cable, ends: [/b, /a]}` reads); two different pairs are refused `stated-twice`.
  Leave the ends in the blueprint if every instance uses that pair. For varying ends, declare
  `params: {ends: required}` in the blueprint and supply `params: {ends: [a, b]}` on the instance.
- **Matching a shared inventory by a holder's variable.** A grouped column under N holders that selects a shared
  inventory by a match on the holder's variable (`{nodes: /inv, match: {attrs.id: '$s'}, group_by: attrs.rack}`)
  visits every row of the inventory for each holder, so its time grows with the inventory times the holders.
  Key the inventory by the holder's value and name the row by its coordinate
  (`{nodes: '/inv[$s]', group_by: attrs.rack}`) to visit only the holder's rows.
- **A holder match that depends on another rule.** A rule naming a holder is refused when only its held links
  meet the `match`. The message can omit a held link when another rule supplies the value it matches.
  Name the held links directly in the rule.
- **An expansion variable in a holder match.** If only a held link meets a condition such as
  `match: {capacity: $limit}`, a rule naming its holder can report `unbound-variable` even when `expand`
  supplies `$limit`. Name the held link in the rule's selection.
- **The word `required` in a blueprint.** In a blueprint, `required` as a field's or a map leaf's whole value is
  always a gap, including in tags and in parameter defaults. An item of a list is data: `attrs.label: [required]` is
  the list `[required]`. *Workaround:* supply that text on the instance.
- **A child named `attrs`.** A parameter such as `attrs.count` can name a field on that child and a tag on the
  instance. The model refuses the ambiguous path with `names-two`. *Workaround:* rename the child.
- **`==` compares what is written.** Two models that differ only in how a statement is spelt, where only the model
  shows the two to be one, are not `==`:
  - a variable renamed, or two axes renamed with their uses;
  - an address spelt from its holder and from the root where a relative address does not start at the root;
  - a blueprint's own field spelt two ways;
  - a selector beside the address it finds;
  - `expand` written apart with the same effect.

  *Workaround:* compare the tables (`rows`, `column`, `relation`, `effective`). A demand's source is
  `demands.relation('source')`. For the network and the domains, use `view_digest(model)`.
- **One spelling per key path.** A model must have a written form. When two declarations give different forms
  of a field that does not unite, `build_model` and `read_model` refuse the input with `missing-rule` and the
  places of both declarations. This applies even when the declarations resolve to the same rows. For example,
  use either `segments: [s]` or `segments: [/h/s]` for the same member of `h`, including when the member is
  named both `r[01]` and `r[1]`. The same rule covers a literal location and a variable or selector naming it,
  different orders of values on one axis, and parameter selectors with different `match` conditions.
- **A rule that reads one key of an end-keyed or alternative map and sets another.** A rule that matches
  `hardware.a.count` on a link and sets `hardware.b.count`, or matches `forwarding.admission` on a domain and sets
  `forwarding.routing`, is refused `cycle`: the planner takes such a field whole. *Workaround:* select the record by
  a tag of its own (`match: {attrs.policy: add}`), or state both values in the record.
- **An empty section and `==`.** A model with an empty section, in the model file or from a library
  (`components: {}`, `blueprints: {}`), is not `==` to the same model without it, though every read is equal. Its
  written text keeps the empty section and reads back `==`. *Workaround:* compare the tables, or leave out a
  section, or a library, that defines nothing (a library of `{}` is `==` to none).
- **A library file with no mapping.** A library file of zero bytes, or of only a comment, is refused `type`
  ("document must be a map") at the library, as a model file is. *Workaround:* write `{}`.
- **A variable in a parameter's path.** A parameter such as `'rack[$k].sw.attrs.role'` is refused `missing-rule`, also
  where the instance binds `$k` (a counted instance, an `expand`): the statement does not say whether such a path reads
  the instance's number. *Workaround:* give each member's value in its own keyed record (`'dc[1]': {nodes: {'rack[1]':
  {nodes: {sw: {attrs.role: spine}}}}}`), or name the coordinate, a range or the family in the path.
- **A tag key with a bracketed `$` name in a parameter's dotted path.** A blueprint parameter whose dotted path
  ends in such a tag key (`params: {'attrs.Capex [$M]': 2.4}`) is refused `missing-rule` ("a variable in a parameter's
  path"), at the blueprint's parameter and at an instance's value alike: the bracketed `$M` is read as a variable
  index. *Workaround:* give the tag through the map form (`params: {attrs: {'Capex [$M]': 2.4}}`) or in the record's
  own `attrs`; both keep the key as written.

- **A selector inside an entry of `segments`.** This is refused
  with `missing-rule` at the entry. Name the element by address.
- **A counting form on a family with both a column and a count.** This is
  refused with `missing-rule` at the counting form. Name the
  intended members by their explicit coordinates.
- **Partially surveyed courses.** A chain with no ends of its own can
  consist of one course whose two ends are known. For a course with surveyed
  places inside it and an unsurveyed segment, the reader needs the segment's
  ends if the course has an unknown end, the chain states its own ends,
  or the chain includes other parts. The reader then refuses with `presence`
  at the segment. Give the segment its ends or take it out of the course.
  A chain that fails by the course's ends gives `broken-chain`.
- **Unequal family widths in a bound address.** Link ends such as
  `$site/rack` can match a different number of racks for each expanded
  site. The temporary coordinate block is padded to its widest match.
  Write separate link declarations for sets of sites with very different
  rack counts to keep the temporary blocks small.
- **Condition checks that need evaluation.** A `contains` condition on a free
  tag checks the tag values on its candidates. An empty roster supplies no
  tag values to check. A rule checks an operand that uses a captured index
  after the index is captured. To check a condition while writing a model,
  use a known candidate that exercises the condition.
- **References in a view digest.** A key by link end or carrier must name one
  address or one family. Replace a range with individual addressed link
  records or carrier keys.
- **Missing targets in counted equipment references.** A bound reference such as
  `hardware.component: 'O[$k]'` reports a missing target at the family's
  statement, with the missing component address. Give the component family
  matching members or supply the component on a keyed member.


- **A node and a link holder with the same address.** A domain that fills
  its membership by selecting wires in service can be refused with
  `cycle` if a selected wire belongs to a link holder that shares its
  address with a node. Give the node and the link holder different names.

- **Routing domains with contained membership.** A nonempty routing domain
  whose named devices and member wires all belong to another routing domain
  is refused. Give each routing domain a member of its own, or make the
  contained domain a plain domain if it only groups elements.
- **Dense routing domains of different sizes.** When routing domains share
  many members, the number of containment comparisons can grow with the
  square of the number of domains even if none contains another. Use plain
  domains for groups that only name members, or give routing domains more
  distinct memberships when their routing roles allow it.
- **Several independent faults.** The reader reports the faults from the first check that refuses. Correct them
  and read the model again.
- **Wires with no routing pair.** One routing domain owning the wire supplies both sides. Otherwise each end
  needs exactly one domain naming it. Read `pair_reason`, `pair_owners` and the two `pair_names_*` relations
  for the wire to see what the model found.
- **Placement over routing domains.** Each placement demand needs one domain over all its sources, with a
  default forwarding or one mesh selecting it. Routing domains do not split the demand into segments.
- **Large LSP set designs.** In controlled placement, an LSP set whose total design exceeds `2^63 - 1`
  whole units still supports placement and outputs unrelated to capture. NetGraph refuses each output
  that reads the captured installation: the plan, captured forwarding and the mesh's cost distribution.
  The error names the set, its total and the bound.

- **Numbers and words YAML reads two ways.** A plain `1e3`, `1.0e3`, `1e+6`, `1_000`, `012`, `yes`, `on`, or an unquoted
  date is refused (`type`, `unquoted-date`), because YAML 1.1 and 1.2 read it differently. Write the number
  as YAML 1.2 reads it (`1000`, `1.0e+3`), or quote it for text. For a flag, write `true` or `false`, or quote
  it for text. Quote a date for text. A `null` or an empty value states nothing and is refused (`null`), so leave
  the key out. Quote a number used as a key (`attrs: {10: x}`) to avoid `invalid-name`.
- **Recorded-table replay.** Without recorded offers, admission comes from the carrying domain or mesh.
  NetGraph refuses a controlled capture without recorded offers when a claim uses a physical router in two
  forwarding contexts (domain and destination).
  This includes `s → b → c → b → t` when `b` is used in two contexts, and walks that reach the same
  router on separate branches. Whole-unit admission requires each physical direction's budget once per path.
  For example, a fork
  weighted 3:1 can send both branches through the same router in different domains. The first branch's next
  link carries two units, so the third unit cannot be admitted. Merging at the router and splitting again can
  suggest four units fit, although the recorded walk then delivers only three. Use `admission: none` or record
  the offers to deliver that walk without admission.
- **An empty failure list.** `failures: []` is refused. Leave `failures` out to ask for the case without failures.
- **`max_flow` questions.** Under `mode: combine` a `max_flow` refuses pooled ends that share a leaf. This applies
  to the two ends of an ungrouped question or to the two ends of one branch when an end is grouped.
  Write `mode: pairwise`, which answers zero for a leaf to itself, or groups whose branches have disjoint ends.
- **Replaying a `combine` demand.** A recorded table can replay `combine` if each branch has one source
  and one destination after grouping. See the [grouped offer example](language.md#15-recorded-forwarding-tables).
  For a branch with multiple leaves at either end, use `mode: pairwise` to avoid `missing-rule`.
- **Ranges and counts.** A reversed range (`x[3..1]`), a range with variable bounds (`[$lo..$hi]`) and a negative
  `count` are refused (`missing-rule`). Write ranges in increasing order with fixed bounds; `count: 0` makes no members.
  `priority` and `metric` are whole numbers.
- **Time questions.** The model binds time facts and cases but does not execute the simulator. A time question
  cannot use a TE mesh. Capture offsets are runner options, not model fields. A timed run starts from the
  network as written, not from a previously settled maintenance plan state.
