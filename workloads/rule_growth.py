"""Check hand-derived facts and time generated rules and families."""

import argparse
from collections.abc import Callable
from pathlib import Path
from statistics import median
from time import perf_counter

import netlab_model
from netlab_model import Absent, Model, build_model

Document = dict[str, object]
Oracle = Callable[[Model], None]


def per_pod(size: int) -> tuple[Document, Document, Oracle]:
    nodes: dict[str, object] = {}
    stated: dict[str, object] = {}
    rules: list[Document] = []
    expected: dict[str, str] = {}
    for i in range(size):
        name, tag = f"pod{i:06d}", f"p{i}"
        nodes[name] = {"nodes": {"s": {"count": 4}}}
        stated[name] = {"nodes": {"s": {"count": 4, "attrs": {"pod": tag, "role": "leaf"}}}}
        rules.append({"nodes": f"{name}/s", "set": {"attrs.pod": tag, "attrs.role": "leaf"}})
        expected.update({f"{name}/s[{index}]": tag for index in range(1, 5)})

    def check(model: Model) -> None:
        rows = model.nodes.rows(list(expected))
        assert model.nodes.column("attrs.pod").decode(rows) == list(expected.values())
        assert model.nodes.column("attrs.role").decode(rows) == ["leaf"] * (4 * size)

    return {"network": {"nodes": nodes}, "rules": rules}, {"network": {"nodes": stated}}, check


def placement(size: int) -> tuple[Document, Document, Oracle]:
    physical = {"room": {"count": size}}
    rules = [{"nodes": "sw[$k]", "set": {"location": "room[$k]"}}]
    record = {
        "network": {
            "nodes": {"sw": {"expand": {"vars": [{"k": list(range(1, (size) + 1))}]}, "location": "room[$k]"}}
        },
        "physical": physical,
    }

    def check(model: Model) -> None:
        names = [f"room[{i}]" for i in range(1, size + 1)]
        assert model.nodes.column("location").decode(range(size)) == names

    return (
        {"network": {"nodes": {"sw": {"count": size}}}, "physical": physical, "rules": rules},
        record,
        check,
    )


def grouped_beside_links(size: int) -> tuple[Document, Document, Oracle]:
    links = {f"w{i:06d}": {"ends": ["a", "b"], "capacity": 1} for i in range(size)}
    nodes: dict[str, object] = {"a": {}, "b": {"attrs.site": "blue"}}
    grouped = {"expand": {"vars": [{"g": {"nodes": "b", "group_by": "attrs.site"}}]}}
    explicit = {"expand": {"vars": [{"g": ["blue"]}]}}

    def check(model: Model) -> None:
        assert list(model.nodes.addresses) == ["a", "b", "rack[blue]"]
        assert list(model.links.addresses) == list(links)
        assert model.links.column("end_a").decode(range(size)) == ["a"] * size
        assert model.links.column("end_b").decode(range(size)) == ["b"] * size

    return (
        {"network": {"nodes": {**nodes, "rack": grouped}, "links": links}},
        {"network": {"nodes": {**nodes, "rack": explicit}, "links": links}},
        check,
    )


def literal_names(size: int) -> tuple[Document, Document, Oracle]:
    names = [f"sw{i:06d}" for i in range(size)]
    writers, readers = names[::2], names[1::2]
    nodes = {**{name: {} for name in writers}, **{name: {"attrs.ready": True} for name in readers}}
    writes = [{"nodes": name, "set": {"attrs.ready": True}} for name in writers]
    reads = [{"nodes": name, "match": {"attrs.ready": True}, "set": {"attrs.hit": True}} for name in readers]
    stated = {
        **{name: {"attrs.ready": True} for name in writers},
        **{name: {"attrs.ready": True, "attrs.hit": True} for name in readers},
    }

    def check(model: Model) -> None:
        assert list(model.nodes.addresses) == names
        assert model.nodes.column("attrs.ready").decode(range(size)) == [True] * size
        expected = [Absent() if i % 2 == 0 else True for i in range(size)]
        assert model.nodes.column("attrs.hit").decode(range(size)) == expected

    return {"network": {"nodes": nodes}, "rules": [*reads, *writes]}, {"network": {"nodes": stated}}, check


def literal_dependencies(size: int) -> tuple[Document, Document, Oracle]:
    names = [f"sw{i:06d}" for i in range(size)]
    nodes = {name: {} for name in names}
    writes = [{"nodes": name, "set": {"attrs.ready": True}} for name in names]
    reads = [{"nodes": name, "match": {"attrs.ready": True}, "set": {"attrs.hit": True}} for name in names]
    stated = {name: {"attrs.ready": True, "attrs.hit": True} for name in names}

    def check(model: Model) -> None:
        assert list(model.nodes.addresses) == names
        for tag in ("ready", "hit"):
            assert model.nodes.column(f"attrs.{tag}").decode(range(size)) == [True] * size

    return {"network": {"nodes": nodes}, "rules": [*reads, *writes]}, {"network": {"nodes": stated}}, check


def family_dependencies(size: int) -> tuple[Document, Document, Oracle]:
    family = {"site": {"count": size, "nodes": {"r": {"count": 2}}}}
    reads: list[Document] = []
    writes: list[Document] = []
    stated: dict[str, object] = {**family}
    addresses: list[str] = []
    tags: list[int] = []
    for i in range(1, size + 1):
        name = f"site[{i}]"
        selector = f"{name}/**"
        writes.append({"nodes": selector, "set": {"attrs.tag": i}})
        reads.append({"nodes": selector, "match": {"attrs.tag": i}, "set": {"attrs.seen": True}})
        attrs = {"tag": i, "seen": True}
        stated[name] = {"attrs": attrs, "nodes": {"r": {"attrs": attrs}}}
        addresses.extend((name, f"{name}/r[1]", f"{name}/r[2]"))
        tags.extend((i, i, i))

    def check(model: Model) -> None:
        assert list(model.nodes.addresses) == addresses
        assert model.nodes.column("attrs.tag").decode(range(3 * size)) == tags
        assert model.nodes.column("attrs.seen").decode(range(3 * size)) == [True] * (3 * size)

    return {"network": {"nodes": family}, "rules": [*reads, *writes]}, {"network": {"nodes": stated}}, check


def blueprint_sites(size: int) -> tuple[Document, Document, Oracle]:
    names = [f"site{i:06d}" for i in range(size)]
    blueprints = {"Site": {"attrs.model": "router"}}
    nodes = {name: {"blueprint": "Site"} for name in names}
    written = {name: {"blueprint": "Site", "attrs.owner": "ops"} for name in names}

    def check(model: Model) -> None:
        assert list(model.nodes.addresses) == names
        assert model.nodes.column("attrs.model").decode(range(size)) == ["router"] * size
        assert model.nodes.column("attrs.owner").decode(range(size)) == ["ops"] * size

    return (
        {
            "blueprints": blueprints,
            "network": {"nodes": nodes},
            "rules": [{"nodes": "*", "set": {"attrs.owner": "ops"}}],
        },
        {"blueprints": blueprints, "network": {"nodes": written}},
        check,
    )


def two_halves(size: int) -> tuple[Document, Document, Oracle]:
    nodes = {"a": {}, "b": {}}
    wire = {"count": size, "ends": ["a", "b"], "capacity": 1}
    half = size // 2
    selections = {f"l[1..{half}]": "x", f"l[{half + 1}..{size}]": "y"}
    rules = [{"links": part, "set": {"attrs.tier": tag}} for part, tag in selections.items()]
    written = {"l": wire, **{part: {"attrs.tier": tag} for part, tag in selections.items()}}

    def check(model: Model) -> None:
        assert len(model.links) == size
        assert model.links.column("end_a").decode(range(size)) == ["a"] * size
        assert model.links.column("end_b").decode(range(size)) == ["b"] * size
        assert model.links.column("attrs.tier").decode(range(size)) == ["x"] * half + ["y"] * (size - half)

    return (
        {"network": {"nodes": nodes, "links": {"l": wire}}, "rules": rules},
        {"network": {"nodes": nodes, "links": written}},
        check,
    )


def family_with_traffic(size: int, kind: str) -> tuple[Document, Document, Oracle]:
    family = "w" if kind == "links" else "sw"
    nodes: dict[str, object] = {"a": {}, "b": {}}
    links: dict[str, object] = {"w": {"ends": ["a", "b"], "capacity": 1}}
    body: Document = {"count": size}
    if kind == "links":
        body["ends"] = ["a", "b"]
        body["capacity"] = 1
    values = {"nodes": nodes, "links": links}
    written = {**values, kind: {**values[kind], family: {**body, "attrs.tier": "ops"}}}
    rules = [{kind: family, "set": {"attrs.tier": "ops"}}]
    traffic = {
        "demands": {"d": {"source": "a", "destination": "b", "rate": 1}},
        "questions": {"q": {"type": "placement", "demands": "d"}},
    }

    def check(model: Model) -> None:
        table = model.tables()[kind]
        rows = table.rows([family])
        assert len(rows) == size and table.column("attrs.tier").decode(rows) == ["ops"] * size
        if kind == "links":
            assert table.column("end_a").decode(rows) == ["a"] * size
            assert table.column("end_b").decode(rows) == ["b"] * size
        assert model.demands.address(model.questions.relation("demands").targets_at(0)) == ["d"]
        assert model.nodes.address(model.demands.relation("source").targets_at(0)) == ["a"]
        assert model.nodes.address(model.demands.relation("destination").targets_at(0)) == ["b"]

    return (
        {**traffic, "network": {**values, kind: {**values[kind], family: body}}, "rules": rules},
        {
            **traffic,
            "network": written,
        },
        check,
    )


def routing_family(size: int) -> tuple[Document, Document, Oracle]:
    forwarding = {"routing": "shortest_paths"}
    body = {"count": size}
    rule = {"domains": "pod", "set": {"forwarding": forwarding}}

    def check(model: Model) -> None:
        rows = model.domains.rows(["pod"])
        assert len(rows) == size
        assert model.domains.column("forwarding").decode(rows) == [forwarding] * size

    return (
        {"domains": {"pod": body}, "rules": [rule]},
        {"domains": {"pod": {**body, "forwarding": forwarding}}},
        check,
    )


def keyed_blueprint_groups(size: int) -> tuple[Document, Document, Oracle]:
    family = {"count": size, "blueprint": "Site"}
    grouped = {"vars": [{"j": {"nodes": "seed", "group_by": "attrs.zone"}}]}
    computed: dict[str, object] = {"site": family}
    written: dict[str, object] = {"site": {**family, "attrs.owner": "ops"}}
    expected: list[str] = []
    for index in range(1, size + 1):
        name, zone = f"site[{index}]", f"z{index % 3}"
        seed = {"attrs.zone": zone}
        computed[name] = {"nodes": {"seed": seed}}
        written[name] = {"nodes": {"seed": seed, "rack": {"expand": {"vars": [{"j": [zone]}]}}}}
        expected.append(f"{name}/rack[{zone}]")

    def check(model: Model) -> None:
        assert [address for address in model.nodes.addresses if "/rack[" in address] == expected
        assert model.nodes.column("attrs.owner").decode(model.nodes.rows(["site"])) == ["ops"] * size

    return (
        {
            "blueprints": {"Site": {"nodes": {"seed": {}, "rack": {"expand": grouped}}}},
            "network": {"nodes": computed},
            "rules": [{"nodes": "site", "set": {"attrs.owner": "ops"}}],
        },
        {"blueprints": {"Site": {"nodes": {"seed": {}}}}, "network": {"nodes": written}},
        check,
    )


def independent_groups(size: int) -> tuple[Document, Document, Oracle]:
    names = [f"site{i:06d}" for i in range(1, size + 1)]
    inventory = {"count": size, "attrs.zone": "eu"}
    computed: Document = {"inventory": inventory}
    written: Document = {"inventory": inventory}
    for index, name in enumerate(names, 1):
        computed[name] = {
            "expand": {"vars": [{"z": {"nodes": f"inventory[{index}]", "group_by": "attrs.zone"}}]}
        }
        written[name] = {"expand": {"vars": [{"z": ["eu"]}]}}
        computed[f"{name}[eu]"] = written[f"{name}[eu]"] = {"attrs.serial": index}

    def check(model: Model) -> None:
        assert list(model.nodes.addresses) == [
            *(f"inventory[{index}]" for index in range(1, size + 1)),
            *(f"{name}[eu]" for name in names),
        ]
        assert model.nodes.column("attrs.serial").decode(range(size, 2 * size)) == list(range(1, size + 1))

    return {"network": {"nodes": computed}}, {"network": {"nodes": written}}, check


def partial_member_keys(size: int) -> tuple[Document, Document, Oracle]:
    sites = [f"site{i:06d}" for i in range(size)]
    roles = ["blue", "red"]
    shape = {"expand": {"vars": [{"site": sites}, {"role": roles}]}}
    overlays = {f"unit[{site}][*]": {"attrs.serial": i} for i, site in enumerate(sites)}
    computed = {"unit": shape, **overlays}
    written = {"unit": {**shape, "attrs.owner": "ops"}, **overlays}

    def check(model: Model) -> None:
        rows = range(2 * size)
        assert list(model.nodes.addresses) == [f"unit[{site}][{role}]" for site in sites for role in roles]
        assert model.nodes.column("attrs.serial").decode(rows) == [i for i in range(size) for _ in roles]
        assert model.nodes.column("attrs.owner").decode(rows) == ["ops"] * (2 * size)

    return (
        {"network": {"nodes": computed}, "rules": [{"nodes": "unit", "set": {"attrs.owner": "ops"}}]},
        {"network": {"nodes": written}},
        check,
    )


def blueprint_shape_parameter(size: int) -> tuple[Document, Document, Oracle]:
    names = [f"p{i:06d}" for i in range(size)]
    shape = {"expand": {"vars": [{"v": names}]}}
    shared = {"attrs.vendor": "V"}
    network = {
        "nodes": {
            "dev": {"blueprint": "Device"},
            **{f"dev[{name}]": {"attrs.asset": index} for index, name in enumerate(names)},
        }
    }

    def check(model: Model) -> None:
        rows = range(size)
        assert list(model.nodes.addresses) == [f"dev[{name}]" for name in names]
        assert model.nodes.column("attrs.asset").decode(rows) == list(rows)
        assert model.nodes.column("attrs.vendor").decode(rows) == ["V"] * size

    return (
        {"blueprints": {"Device": {**shared, "params": shape}}, "network": network},
        {"blueprints": {"Device": {**shared, **shape}}, "network": network},
        check,
    )


def distinct_assets(size: int) -> tuple[Document, Document, Oracle]:
    assets = [f"asset{i:06d}" for i in range(size)]
    family = {"expand": {"vars": [{"id": assets}]}, "attrs.asset": "$id"}
    peers = {"a": {}, "z": {}}
    traffic = {"demands": {"load": {"source": "a", "destination": "z", "rate": 1}}}

    def check(model: Model) -> None:
        rows = model.nodes.rows(["sw"])
        assert model.nodes.column("attrs.asset").decode(rows) == assets
        assert model.nodes.column("attrs.owner").decode(rows) == ["ops"] * size
        assert model.nodes.address(model.demands.relation("source").targets_at(0)) == ["a"]
        assert model.nodes.address(model.demands.relation("destination").targets_at(0)) == ["z"]

    return (
        {
            **traffic,
            "network": {"nodes": {**peers, "sw": family}},
            "rules": [{"nodes": "sw", "set": {"attrs.owner": "ops"}}],
        },
        {**traffic, "network": {"nodes": {**peers, "sw": {**family, "attrs.owner": "ops"}}}},
        check,
    )


def holder_inventory_match(size: int) -> tuple[Document, Document, Oracle]:
    names = [f"s{i:06d}" for i in range(size)]
    inventory = {"expand": {"vars": [{"id": names}]}, "attrs.id": "$id", "attrs.rack": "edge"}
    by_match = {"nodes": "/inv", "match": {"attrs.id": "$s"}, "group_by": "attrs.rack"}
    by_coordinate = {"nodes": "/inv[$s]", "group_by": "attrs.rack"}

    def document(selection: Document) -> Document:
        site = {
            "expand": {"vars": [{"s": names}]},
            "nodes": {"rack": {"expand": {"vars": [{"r": selection}]}}},
        }
        return {"network": {"nodes": {"inv": inventory, "site": site}}}

    def check(model: Model) -> None:
        assert [address for address in model.nodes.addresses if "/rack[" in address] == [
            f"site[{name}]/rack[edge]" for name in names
        ]

    return document(by_match), document(by_coordinate), check


def grouped_by_member_tags(size: int) -> tuple[Document, Document, Oracle]:
    tags = [f"p{i:06d}" for i in range(1, size + 1)]
    nodes = {
        "leaf": {"count": size},
        "agg": {"expand": {"vars": [{"p": {"nodes": "leaf", "group_by": "attrs.pod"}}]}},
    }
    rules = [{"nodes": f"leaf[{i}]", "set": {"attrs.pod": tag}} for i, tag in enumerate(tags, 1)]
    written = {**nodes, **{f"leaf[{i}]": {"attrs.pod": tag} for i, tag in enumerate(tags, 1)}}

    def check(model: Model) -> None:
        assert list(model.nodes.addresses) == [
            *(f"agg[{tag}]" for tag in tags),
            *(f"leaf[{i}]" for i in range(1, size + 1)),
        ]
        tag = model.nodes.column("attrs.pod")
        assert tag.decode(model.nodes.rows(["leaf"])) == tags
        assert tag.decode(model.nodes.rows(["agg"])) == [Absent()] * size

    return {"network": {"nodes": nodes}, "rules": rules}, {"network": {"nodes": written}}, check


def bound_circuit_keys(size: int) -> tuple[Document, Document, Oracle]:
    physical = {"p": {}, "q": {}, "x": {"ends": ["p", "q"], "physical": {"lane": {"count": size}}}}
    nodes = {"a": {"location": "p"}, "b": {"location": "q"}}
    wire = {
        "expand": {"vars": [{"g": list(range(1, (size) + 1))}]},
        "ends": ["a", "b"],
        "capacity": 5,
        "via": {"x/lane[$g]": 1},
    }
    names = [f"l[{i}]" for i in range(1, size + 1)]
    carriers = [f"x/lane[{i}]" for i in range(1, size + 1)]
    tag = {"attrs.marked": True}
    rules = [{"links": name, "match": {"capacity": 5}, "set": tag} for name in names]

    def check(model: Model) -> None:
        links = model.links
        assert list(links.addresses) == names
        assert links.effective("capacity").value.decode(range(size)) == [5] * size
        assert links.column("attrs.marked").decode(range(size)) == [True] * size
        over = links.relation("runs_over")
        assert [model.physical.address(over.targets_at(row)) for row in range(size)] == [
            [carrier] for carrier in carriers
        ]

    return (
        {"physical": physical, "network": {"nodes": nodes, "links": {"l": wire}}, "rules": rules},
        {"physical": physical, "network": {"nodes": nodes, "links": {"l": {**wire, **tag}}}},
        check,
    )


def link_equipment(size: int) -> tuple[Document, Document, Oracle]:
    names = [f"l{i:06d}" for i in range(size)]
    wire = {"ends": ["a", "b"], "capacity": 1}
    parts = {"components": {"optic": {}}}
    nodes = {"a": {}, "b": {}}

    def optics(count: int) -> Document:
        return {"hardware": {"a": {"component": "optic", "count": count}}}

    def check(model: Model) -> None:
        assert list(model.links.addresses) == names
        assert model.links.column("hardware.a.component").decode(range(size)) == ["optic"] * size
        assert model.links.column("hardware.a.count").decode(range(size)) == list(range(1, size + 1))

    return (
        {
            **parts,
            "network": {"nodes": nodes, "links": {name: wire for name in names}},
            "rules": [{"links": name, "set": optics(count)} for count, name in enumerate(names, 1)],
        },
        {
            **parts,
            "network": {
                "nodes": nodes,
                "links": {name: {**wire, **optics(count)} for count, name in enumerate(names, 1)},
            },
        },
        check,
    )


def main() -> None:
    workloads = {
        "per-pod": per_pod,
        "placement": placement,
        "grouped-beside-links": grouped_beside_links,
        "literal-names": literal_names,
        "literal-dependencies": literal_dependencies,
        "family-dependencies": family_dependencies,
        "blueprint-sites": blueprint_sites,
        "two-halves": two_halves,
        "link-family-with-traffic": lambda size: family_with_traffic(size, "links"),
        "node-family-with-traffic": lambda size: family_with_traffic(size, "nodes"),
        "routing-forwarding": routing_family,
        "keyed-blueprint-groups": keyed_blueprint_groups,
        "independent-groups": independent_groups,
        "partial-member-keys": partial_member_keys,
        "blueprint-shape-parameter": blueprint_shape_parameter,
        "holder-inventory-match": holder_inventory_match,
        "distinct-assets": distinct_assets,
        "grouped-by-member-tags": grouped_by_member_tags,
        "bound-circuit-keys": bound_circuit_keys,
        "link-equipment": link_equipment,
    }
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--workload", choices=workloads, default=None)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1] / "src")
    args = parser.parse_args()
    assert Path(netlab_model.__file__).resolve() == args.source.resolve() / "netlab_model/__init__.py"
    print("workload,size,computed_seconds,record_seconds,ratio", flush=True)
    for name, generator in workloads.items():
        if args.workload is not None and name != args.workload:
            continue
        if args.workload is None and name in {"literal-dependencies", "family-dependencies"}:
            continue
        wide = name == "two-halves" or name.endswith("-with-traffic")
        if wide:
            defaults = [20_000, 40_000, 80_000]
        elif name.startswith("routing-"):
            defaults = [64, 128, 256, 512]
        elif name in {"family-dependencies", "link-equipment"}:
            defaults = [1000, 2000, 4000]
        elif name == "distinct-assets":
            defaults = [4096, 8192, 16_384, 32_768]
        elif name == "bound-circuit-keys":
            defaults = [400, 800, 1600]
        else:
            defaults = [128, 256, 512, 1024]
        sizes = args.sizes or defaults
        for size in sizes:
            dynamic, records, check = generator(size)
            samples: tuple[list[float], list[float]] = ([], [])
            for repeat in range(args.repeat):
                for form in (0, 1) if repeat % 2 == 0 else (1, 0):
                    start = perf_counter()
                    model = build_model((dynamic, records)[form])
                    samples[form].append(perf_counter() - start)
                    check(model)
                    del model
            computed, static = map(median, samples)
            print(f"{name},{size},{computed:.6f},{static:.6f},{computed / static:.2f}", flush=True)


if __name__ == "__main__":
    main()
