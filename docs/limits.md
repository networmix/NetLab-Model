# Known modelling limits

This page collects what the language and the solvers cannot do, with what to write instead. A refusal has the rule given
in parentheses.

## Rows per build

By default, a build may make 10,000,000 rows in each table, in each relation, such as the ends of all demands or the
members of all domains, and in each matrix that it uses to resolve a selection. The combinations of one `expand` have
the same limit. The size is checked before the rows are made, so a mistyped `count` is refused (`too-large`) and does
not fill the memory. Narrow the population or the selection, or pass a larger `max_rows` to the [build
call](results.md#the-calls).

Some sizes are upper bounds. Links count every combination of their ends, repeats and pairs of a node with itself
included, a rule counts members that are there already, and a selection counts its longest row for every member. A build
close to the limit can therefore be refused although its tables would fit.

The limit does not cover the size of a row, the number of messages (routing domains with equal members report every
pair), the rows that all steps of one `expand` in a rule select together, an address that repeats `**`, or selections
and questions on a model that is built. The exception is the number of BGP sessions, since a full mesh of n routers has
n(n-1)/2.

Repeated structure is cheaper with `count`, `expand` or blueprints than with a record for each element, also in a stored
model, which keeps the place and text of every record. To read a large model several times, save it with `save_model`
and open it with `load_model`.

Three forms can make a build slow:

- A long chain of rules in which each one selects by what the previous one sets. State fixed values in the records, or
  name elements by address.
- Many rules that each add a tag to the same elements. Write the tags in the records.
- A grouped column under many holders that selects from a shared inventory by a variable of the holder, such as
  `{nodes: /inv, match: {attrs.id: '$s'}, group_by: attrs.rack}`. It visits the whole inventory for every holder. Key
  the inventory by that value and write `{nodes: '/inv[$s]', group_by: attrs.rack}`.

Two more forms take more memory or time than their result suggests. An end such as `$site/rack` reserves room for the
site with the most racks at every site, so write separate link records for sets of sites of very different size. Many
routing domains with almost the same members are compared pairwise. Use domains without routing fields where only a
group is needed.

## Files, blueprints and families

- **A definition in two files.** Each blueprint and component belongs to one file, and a second one is refused
  (`stated-twice`). A record such as `network.nodes.n` cannot be split between two files either, because only the model
  has a `network`. The text that `write_model` returns contains the definitions of the libraries, so read it alone.
- **Another value for one member.** The record of a member, such as `'leaf[3]'`, can replace a fact that its family
  states, but not a defining field such as `count`, `ends` or `rate`, a value from a blueprint, or a parameter that the
  family gives (`stated-twice`). Split the family if a defining field differs. For a value from a blueprint, declare the
  field as a parameter, `Leaf: {params: {hardware.component: X}}`, and give the member
  `'leaf[3]': {params: {hardware.component: Y}}`. If the family itself writes the parameter, move that value to the
  default of the blueprint.
- **Another value by a rule.** A rule must agree with the values that are written. Leave the field off the family and
  use a rule for each value.
- **The `ends` of a blueprint.** An instance can repeat them in any order, but not change them. Declare
  `params: {ends: required}` if they differ.
- **The word `required`.** As the whole value of a field in a blueprint it is a gap that must be filled, in tags and
  defaults too. The text can only be given on the instance, or as an item of a list.
- **A child named `attrs`.** A parameter `attrs.count` could then be a tag of the instance or a field of the child, and
  is refused (`names-two`). Rename the child.
- **Variables in the path of a parameter** (`missing-rule`). Give each member its value in its own record,
  `'dc[1]': {nodes: {'rack[1]': {nodes: {sw: {attrs.role: spine}}}}}`, or name a coordinate, a range or the family. A
  tag name with brackets and a `$`, such as `Capex [$M]`, is read as such a path too. Make the whole map of tags the
  parameter, `params: {attrs: {'Capex [$M]': 1}}` in the blueprint, and give `params: {attrs: {'Capex [$M]': 2.4}}`.
- **Dots in tag names.** `attrs: {peers: {'10.0.0.1': {asn: 65001}}}` becomes nested maps. Put the address in a value:
  `attrs: {peers: [{address: '10.0.0.1', asn: 65001}]}`.
- **Alternatives by dotted keys.** `forwarding.domain: {n: D}` beside `forwarding: {table: T}` is refused
  (`unknown-key`), since each dotted key is a statement of its own. Write one map,
  `forwarding: {table: T, domain: {n: D}}`.
- **Two records for one member.** `r[1]` and `r[01]` are the same member. If both state a field, the values must agree
  (`stated-twice`), and values that mean the same can still be refused because they are written differently. That
  happens to the `source` of a demand if one record gives an address and the other a selection with `match`
  (`stated-twice`) or a variable (`missing-rule`), and under a holder to an address written from the holder beside one
  written from the root, such as `segments: [s]` and `segments: [/h/s]` (`missing-rule`). At the root, `A` and `/A` are
  the same address. State the field in one of the records.
- **Grouping by the family's own section.** A grouped column over `'**'` of its own section would read the family that
  it makes (`cycle`). Name the source, as in `{nodes: seed, group_by: attrs.zone}`.
- **Counting forms on families with columns.** `[position 1 in cycles of 2]` needs a family made by `count` alone. It is
  refused for a family made by `expand` (`name-does-not-resolve`) or by both (`missing-rule`). Name the members of such
  families by their coordinates.
- **Selections in `segments`** (`missing-rule`). Write the address of each segment.

## Rules

- **A default for a tag that is not set.**
  `{nodes: '**', match: {attrs.role: {exists: false}}, set: {attrs.role: leaf}}` reads what it writes (`cycle`). Write
  the default in the record or the blueprint, or select by another tag.
- **Dependencies between links of one record.** A chain of rules that returns to a field that it already read on one
  member of a link record is a cycle, even if the rules select different links. Write separate records, or members of a
  family.
- **Fields taken as a whole.** A rule that matches `hardware.a.count` and sets `hardware.b.count` is refused (`cycle`),
  since a map by ends is one value. The same applies to `forwarding`. Select by a tag, or write both values in the
  record.
- **Blueprints and recorded tables.** A [rule](language.md#7-rules) cannot change either. Put a fact that the instances
  of a blueprint share in the blueprint, and a note on a recorded table in the document of its producer.
- **Holders and the links in them.** If only held links meet the `match` of a rule that names the holder, the rule is
  refused. The message names those links but omits one whose value comes from another rule. Name the held links in the
  rule.
- **Checks that need elements.** `contains` on a tag is checked against the values that exist, so a rule over an empty
  selection does not show that the condition is wrong. Try a condition on an element that has the field.

## Reading and comparing models

- **Several faults.** The reader reports the faults of the first check that fails. Correct them and read the model
  again. References to failure sets are checked after everything else.
- **`==` compares what is written.** Two models are not equal if they differ in the name of a variable or axis, in an
  address written from the holder or from the root, in two spellings of an address in a blueprint for different kinds,
  or in an empty section such as `components: {}`. Compare the tables (`rows`, `column`, `relation`, `effective`), or
  `view_digest(model)` for the network and the domains.
- **`view_digest`** needs keys that name one address or one family. It refuses `capacity: {'a[1..2]': 1, b: 2}`
  (`missing-rule`). Write the links as separate records.
- **Empty library files.** A file of zero bytes or with only comments is refused (`type`), as for a model. Write `{}`.
- **Stored models.** The checks of an archive find damage, such as missing members and changed checksums, but not a
  deliberate edit that keeps them valid. An archive from other code of the same package version and schema loads as
  well. Rebuild from the source if the current code must compute the model.

## Routing and demands

- **Exclusions.** A computed `wcmp_controller` and time questions do not take demands with an `exclude`
  (`not-implemented`). An `exclude` names nodes, links and directions, not carriers or domains. To avoid the links on a
  duct, select them: `{links: '**', match: {via: duct-7}}`. This finds links that name the carrier itself, not links on
  a chain that contains it.
- **Domains.** Routing domains do not split a demand into segments. The domain of its sources carries it all the way.
- **An AS carries transit traffic unless it says otherwise.** Under `bgp` an AS announces to each neighbour what it
  learned from the others. In a network where sites and backbone planes are ASes, a site then connects two planes: if
  plane 1 has lost its way to site T and plane 2 its link from site S, traffic from S to T can go through plane 1, site U
  and plane 2. If the sites of the real network do not carry such traffic, write `ebgp_export: own` on them
  ([part 8](language.md#what-an-as-announces)), and the traffic is lost. Without it, if S-T and T-S both take such a way
  through full planes with meshes, a static question has [no result](language.md#settled-bgp) for the case.
- **One BGP policy for all neighbours.** `ebgp_export` and `allowas_in` hold for all neighbours of a node. An AS that
  tells its providers of its customers, but not of each other, cannot be written, nor can a node that accepts its own AS
  number from one neighbour only. A link between two nodes of one AS number is always inside the AS
  ([part 8](language.md#what-an-as-accepts)).
- **An iBGP session while forwarding tables are rebuilt.** If one router takes much longer than another to rebuild its
  table after a failure, two nodes of an AS can for a time have a path in one direction only. In a time question the node
  that still has its path keeps the routes that it heard, and the session stays open also beyond the usual hold time of
  BGP, because no timer ends it. A `drop` in one direction leaves the session open for the same reason. The state in
  which the network [settles](language.md#settled-bgp) does not depend on this.
- **Equal BGP paths and names.** The odd unit of a demand goes to the path whose next router comes first by address
  ([settled BGP](language.md#settled-bgp)), so a new name can change a loss by one unit for each demand and split. Use a
  `resolution` that is small against the rates.
- **Loads at a node that drops.** In a static question a direction to or from a node with `effect: drop` has no capacity
  and shows no load, and what was sent into it counts as `lost_path`. A time question shows the load up to the node.
- **Few LSPs and addresses.** A controller shares a scarce link [in proportion to the
  demands](language.md#when-not-everything-fits), but it lays whole LSPs in the order of their addresses. With `count: 1`
  or a small `up_to`, two LSPs can fit on a link one at a time and not together, so a new name can change which one gets
  the link and how much is delivered in total. Use a constant count such as 16 if you compare variants of a network with
  too little room. The parts are then small, and so is what the order decides.
- **Shares of a few units.** The same controller gives every tail of a `combine` demand a whole number of units of
  `resolution`. A new name can move one unit at each tail. On the ways to the tails that are still owed a unit, there may
  be no room for a whole one, but only parts of units on several links. The controller then tries to move one unit of
  another demand to another of its tails, and no chains of moves. If that does not help, the demand keeps its calculated
  share, but an LSP can get less or stay down. For a demand of few units over many tails this can be much of its rate.
  Use a `resolution` that is small against the rate to each tail.
- **Shares of very large demands.** The shares of this controller are exact to one unit for demands of up to 10^12 units
  of `resolution`. The share of a larger demand can be too small by about one unit for each 10^12 of its rate.
- **Shares that do not look ahead.** The same controller fills cheap paths first, also if a demand with another way takes
  room there from one that has none. More could then be delivered than the answer says. The answer shows what a controller
  with this rule does, and not the most that the network can carry. For that, ask a `max_flow` question.
- **Tails of a `distributed_te` mesh that share links.** The [plan for each
  tail](language.md#several-tails-in-one-demand) is made as if it had the shared links alone, also if a tail lies on the
  way to another one or if two demands share a link. More can then be planned over a link than it carries.
- **Links that lose traffic for each other in a ring.** Such links are settled [in whole
  units](language.md#sharing-within-a-priority), and some rings have no result: the loss of the case is unknown. In rare
  cases this depends on the order of the demands, so a new name can change a result, or turn it into an unknown loss or
  back. Do not read an unknown loss as no loss. Another `resolution` can settle a case, and it can also unsettle one.
- **Planes joined by a link.** Demands inside each plane of a backbone are refused if [no link joins the
  planes](language.md#demands-in-separate-networks) and an end can fail. With a single link between them they are one
  network: the question is answered, no traffic changes planes, and that of a failed plane counts as excused.
- **Failures of an end that are not foreseen.** The same refusal looks at each work, each outage and each failure set on
  its own, and in a set at what it always takes with each element that it can also pick. It does not see an end that goes
  down only when several of these coincide, such as both power feeds of a router, one by a failure and one by work, or
  one that a health policy or a gate drains during a run. The answer shows the excused amount. `max_excused: 0` turns it
  into a violation in a placement.
- **A limit for other demands.** Any `max_excused` lets a question about separate networks through, also if it names none
  of the demands that lose an end. Their excused traffic is shown and not judged. Name `'**'` to judge all.
- **Drained links and few LSPs.** If a demand of a `centralized_te` mesh has several tails and the LSPs to a tail are too
  few to use all its ways around directions drained with `last_resort`, more traffic than necessary can cross a drained
  direction, or take a dearer drained path. A higher `count` can avoid it.
- **Pooled demands with a searched scale.** A `combine` branch with several leaves at an end and `admission: none`
  cannot take its `scale` from a `max_scale` question (`not-implemented`). Write a number or use controlled admission.
- **Pooled ends of `max_flow`.** They must not overlap (`missing-rule`). Use `mode: pairwise`, or groups without a
  common leaf.
- **Very large amounts.** Every amount, and the sum of the capacities of all directions of links, must stay below 2^62
  units of `resolution` (`engine-refused`). Write a coarser resolution, or `auto`, which chooses one that fits.
- **Failure lists.** `failures: []` is refused (`missing-rule`). Leave the field out for the network without failures.
- **Routing pairs.** If a link has no pair, `pair_reason`, `pair_owners` and the relations `pair_names_a` and
  `pair_names_b` say what was found.

## Recorded tables

- **Pooled demands.** A table can replay `combine` if every branch has one source and one destination after grouping, as
  in the [example](language.md#15-recorded-forwarding-tables). Otherwise use `mode: pairwise` (`missing-rule`).
- **Controlled admission on crossing walks.** A walk that comes to one router in two forwarding contexts, such as
  `s → b → c → b → t` or two branches that meet there, is refused under `controlled` admission if the table has no
  `offers` (`not-implemented`). Units are admitted one by one, and merging the two visits could admit more than the walk
  delivers. Record the offers, or use `admission: none`.

## Time questions

- A run starts from the network as written and not from a state of maintenance that has settled.
- When tables are captured is an option of the run and not a field of the model.
