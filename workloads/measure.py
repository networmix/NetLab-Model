"""Verify and time public reads of the generated fabric and dependency chains."""

from __future__ import annotations

import argparse
import cProfile
import gc
import hashlib
import json
import os
import resource
import subprocess
import sys
import time
from collections.abc import Iterable, Iterator
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from generate import WIDTHS, write_blocks

WORKLOADS = Path(__file__).resolve().parent
SOURCE = WORKLOADS.parent / "src"
SIZES = json.loads((WORKLOADS / "sizes.json").read_text())
VIEW_PINS = {
    "view-blocks": "13bdafac2720a2b5c17e01c8f2ec4b6f5cc5b2022d6c4563366768672000e1ed",
    "view-records": "8d3036ef995feadb03bc6043620bd3e90833f43bb33b6bf24b98bc9ee9ce35e4",
    "view-domains-63": "768e51a7d73765b293b6852e1f0e32d92266c956512acf8bdcbf90201956cc51",
    "view-domains-125": "6b08fde8fb1cb2c5d6ef4ac5695f405cffb33aaa19b1ca0e5e1cb30382ec8b15",
    "view-domains-250": "f3a4c1e68d61b8ae19df631d55aeb26adba6c5be9656e7c28aa9db484e4a39fa",
}
DOMAIN_VIEW_ROWS = {f"view-domains-{pods}": pods for pods in (63, 125, 250)}
ROWS = (
    "blocks",
    "records",
    "stored",
    "range",
    "selection",
    "odd",
    "rule",
    "conditional",
    "chain-1",
    "chain-10",
    "chain-40",
    "chain-160",
    *(f"wide-{width}-{form}" for width in WIDTHS for form in ("one", "per-pod")),
    *VIEW_PINS,
)
Triple = tuple[str, str, str]


def digest(rows: Iterable[Triple]) -> str:
    result = hashlib.sha256()
    for member, a, b in rows:
        result.update(f"{member}\t{a}\t{b}\n".encode())
    return result.hexdigest()


def access(pods: Iterable[int], racks: int, aggs: int, copies: int) -> Iterator[Triple]:
    for pod in pods:
        root = f"fab/pod[{pod}]"
        for copy in range(1, copies + 1):
            for agg in range(1, aggs + 1):
                for rack in range(1, racks + 1):
                    yield f"{root}/up[{copy}]", f"{root}/agg[{agg}]", f"{root}/rack[{rack}]"


def record_access(pods: Iterable[int], racks: int, aggs: int, copies: int) -> Iterator[Triple]:
    records = sorted((f"fab/up-{pod}-{rack}", pod, rack) for pod in pods for rack in range(1, racks + 1))
    for member, pod, rack in records:
        root = f"fab/pod[{pod}]"
        for copy in range(1, copies + 1):
            for agg in range(1, aggs + 1):
                yield f"{member}[{copy}]", f"{root}/agg[{agg}]", f"{root}/rack[{rack}]"


def conditional_wires() -> Iterator[Triple]:
    for agg in range(1, 5):
        yield "proof-a", f"fab/pod[1]/agg[{agg}]", "fab/pod[1]/rack[1]"
    for spine in (1, 2):
        yield "proof-b", "fab/pod[2]/agg[1]", f"fab/spine[{spine}]"


def wide_wires(width: int, aggs: int) -> Iterator[Triple]:
    for member, pod in sorted((f"wide-{pod}", pod) for pod in range(1, width + 1)):
        for agg in range(1, aggs + 1):
            yield member, f"fab/pod[{pod}]/agg[{agg}]", f"fab/pod[{pod}]/rack[1]"


def expected(size: str, row: str, *, spelling: str = "blocks") -> Iterator[Triple]:
    if row.startswith("chain-"):
        steps = int(row.split("-")[1])
        for member in sorted(f"w-{i}" for i in range(steps + 1)):
            i = int(member.split("-")[1])
            yield member, "a", "b" if i == 0 else f"n-{i}[stage-{i - 1}]"
        return
    size_row = SIZES[size]
    pods, racks, aggs, spines, copies = (
        size_row[key] for key in ("pods", "racks", "aggs", "spines", "copies")
    )
    if row in {"selection", "stored"}:
        selected_access = record_access if row == "stored" and spelling == "records" else access
        yield from selected_access((1,), racks, aggs, copies)
        return
    if row == "range":
        yield from access(range(1, 126), racks, aggs, copies)
        return
    if row == "odd":
        for member, a, b in access(range(1, pods + 1), racks, aggs, copies):
            if int(b.rsplit("[", 1)[-1].rstrip("]")) % 2:
                yield member, a, b
        return
    for pod in range(1, pods + 1):
        for agg in range(1, aggs + 1):
            for spine in range(1, spines + 1):
                yield "fab/fabric", f"fab/pod[{pod}]/agg[{agg}]", f"fab/spine[{spine}]"
    if row == "records":
        yield from record_access(range(1, pods + 1), racks, aggs, copies)
    else:
        yield from access(range(1, pods + 1), racks, aggs, copies)
    if row == "conditional":
        yield from conditional_wires()
    elif row.startswith("wide-"):
        yield from wide_wires(int(row.split("-")[1]), aggs)


def paths(directory: Path, size: str, row: str) -> list[Path]:
    if row.startswith("chain-"):
        return [directory / f"{row}.yaml"]
    spelling = "records" if row in {"records", "view-records"} else "blocks"
    files = [directory / f"{size}-{spelling}.yaml"]
    if row in {"range", "rule"}:
        files.append(WORKLOADS / "range-rule.yaml")
    elif row == "odd" or row in VIEW_PINS:
        files.append(WORKLOADS / "rule.yaml")
    elif row == "conditional":
        files.append(WORKLOADS / "conditional.yaml")
    elif row.startswith("wide-"):
        files.append(directory / f"{row}.yaml")
    return files


def model_file(directory: Path, size: str, row: str) -> Path:
    base, *overlays = paths(directory, size, row)
    if not overlays:
        return base
    (addition,) = overlays
    domains = b""
    if row in DOMAIN_VIEW_ROWS:
        pods = DOMAIN_VIEW_ROWS[row]
        base = directory / f"{row}-blocks.yaml"
        write_blocks(base, {**SIZES[size], "pods": pods})
        racks = SIZES[size]["racks"]
        domains = (
            "domains:\n"
            f"  pod: {{count: {pods}, nodes: 'fab/pod[$k]', transit: false}}\n"
            f"  pod[$p]: {{domains: {{rack: {{count: {racks}, "
            "nodes: 'fab/pod[$p]/rack[$r]', failure: {}}}}\n"
        ).encode()
    model, extra = base.read_bytes(), addition.read_bytes()
    if extra.startswith(b"network:\n"):
        network, separator, tail = model.partition(b"\ndemands:\n")
        assert separator
        extra_links, rules, statements = extra.removeprefix(b"network:\n").partition(b"rules:\n")
        model = network + b"\n" + extra_links + b"demands:\n" + tail + rules + statements
    else:
        model += extra
    path = directory / f"{size}-{row}-model.yaml"
    path.write_bytes(model + domains)
    return path


def model_process(options: argparse.Namespace) -> None:
    from inspect import signature

    import yaml

    import netlab_model
    from netlab_model import read_model, select

    source = options.source.resolve()
    assert Path(netlab_model.__file__).resolve() == source / "netlab_model/__init__.py"
    row, size = options.row, options.size
    path = model_file(options.directory, size, options.spelling if row == "stored" else row)
    # The comparison runner also loads frozen packages with the older call.
    argument = path if "libraries" in signature(read_model).parameters else [path]
    if options.command == "save":
        netlab_model.save_model(read_model(argument), options.archive)
        print(
            json.dumps({"yaml_bytes": path.stat().st_size, "archive_bytes": options.archive.stat().st_size})
        )
        return
    archive = options.archive
    storage = (
        {"spelling": options.spelling, "input": "archive" if archive is not None else "yaml"}
        if row == "stored"
        else {}
    )
    selecting = row in {"range", "odd", "selection", "stored"}
    selector = None
    if selecting:
        name = "read-metric.yaml" if row in {"range", "odd"} else "selection.yaml"
        selector = yaml.safe_load((WORKLOADS / name).read_bytes())

    digesting = row in VIEW_PINS
    if row == "selection" or digesting:
        model = read_model(argument)
    profile = cProfile.Profile() if options.profile else None
    if profile is not None:
        profile.enable()
    if options.gc_off:
        gc.disable()
    before_read = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    start = time.perf_counter()
    if row != "selection" and not digesting:
        model = read_model(argument) if archive is None else netlab_model.load_model(archive)
    read_seconds = time.perf_counter() - start
    after_read = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    selected = select(model, selector) if selecting else None
    fingerprint = netlab_model.view_digest(model) if digesting else None
    seconds = time.perf_counter() - start
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform != "darwin":
        rss *= 1024
        before_read *= 1024
        after_read *= 1024
    if profile is not None:
        profile.disable()
        profile.dump_stats(str(options.profile))

    if digesting:
        pinned = "sha256:" + VIEW_PINS[row]
        assert fingerprint == pinned, (fingerprint, pinned)
        if options.verify:
            print(json.dumps({"row": row, "digest": fingerprint}), flush=True)
            return
    if options.verify:
        links = model.links
        a, b = (links.column(name) for name in ("end_a", "end_b"))
        rows = range(len(links)) if selected is None else selected.rows
        actual = digest((links.addresses[i], a.value_at(i), b.value_at(i)) for i in map(int, rows))
        expected_hash = digest(expected(size, row, spelling=options.spelling))
        assert actual == expected_hash, (actual, expected_hash)
        if row == "rule":
            size_row = SIZES[size]
            backbone = size_row["fabric"]
            tagged = 125 * size_row["racks"] * size_row["aggs"] * size_row["copies"]
            metrics = links.effective("metric").value.decode(rows)
            assert metrics[:backbone] == [1] * backbone
            assert metrics[backbone : backbone + tagged] == [7] * tagged
            assert metrics[backbone + tagged :] == [1] * (size_row["up"] - tagged)
        if row == "conditional":
            writes = links.link_rows(list(conditional_wires()))
            assert links.effective("metric").value.decode(writes) == [7] * 4 + [1] * 2
        if row.startswith("wide-"):
            width = int(row.split("-")[1])
            tagged = select(model, {"nodes": "**", "match": {"attrs.role": "ingress"}})
            assert model.nodes.address(tagged.rows) == [
                f"fab/pod[{pod}]/agg[{agg}]"
                for pod in range(1, width + 1)
                for agg in range(1, SIZES[size]["aggs"] + 1)
            ]
        if row.startswith("chain-"):
            terminal = int(row.split("-")[1])
            expected_values = [1 if name == f"w-{terminal}" else 7 for name in links.addresses]
            assert links.effective("metric").value.decode(range(len(links))) == expected_values
        print(json.dumps({"row": row, **storage, "sha256": actual, "rows": len(rows)}), flush=True)
    else:
        print(
            json.dumps(
                {
                    "row": row,
                    **storage,
                    "seconds": seconds,
                    "rss_bytes": rss,
                    "source": str(source),
                    "read_seconds": read_seconds,
                    "selection_seconds": 0 if digesting else seconds - read_seconds,
                    **({"view_digest": fingerprint} if digesting else {}),
                    "rss_before_read_bytes": before_read,
                    "rss_after_read_bytes": after_read,
                    "gc_enabled": gc.isenabled(),
                }
            ),
            flush=True,
        )


def host_state() -> dict[str, object]:
    state: dict[str, object] = {"load": os.getloadavg(), "gap": time.time() - time.monotonic()}
    for command, key, prefixes in (
        ("/usr/bin/vm_stat", "swap", ("Swapins:", "Swapouts:")),
        ("/usr/bin/pmset", " power", ("Now drawing",)),
    ):
        args = [command, "-g", "batt"] if command.endswith("pmset") else [command]
        result = subprocess.run(args, capture_output=True, text=True, check=False, timeout=5)
        state[key.strip()] = [
            line.strip() for line in result.stdout.splitlines() if line.startswith(prefixes)
        ]
    return state


def run_worker(
    options: argparse.Namespace,
    source: Path,
    *,
    verify: bool = False,
    archive: Path | None = None,
    command: str = "worker",
) -> dict:
    environment = dict(
        os.environ,
        PYTHONPATH=str(source.resolve()),
        OPENBLAS_NUM_THREADS="1",
        VECLIB_MAXIMUM_THREADS="1",
        OMP_NUM_THREADS="1",
    )
    args = [
        sys.executable,
        "-B",
        __file__,
        command,
        str(options.directory),
        options.row,
        "--size",
        options.size,
        "--source",
        str(source),
    ]
    if options.row == "stored":
        args.extend(("--spelling", options.spelling))
    if archive is not None:
        args.extend(("--archive", str(archive)))
    if verify:
        args.append("--verify")
    if options.gc_off:
        args.append("--gc-off")
    if options.profile:
        args.extend(("--profile", str(options.profile)))
    return json.loads(subprocess.check_output(args, env=environment, timeout=250, text=True))


def measure(options: argparse.Namespace, order: Iterable[tuple[str, Path, Path | None]]) -> None:
    samples: dict[str, list[dict]] = {}
    for side, source, archive in order:
        before = host_state()
        result = run_worker(options, source, archive=archive)
        print(json.dumps({"side": side, "before": before, **result, "after": host_state()}), flush=True)
        samples.setdefault(side, []).append(result)
        time.sleep(0.15)
    for side, rows in samples.items():
        if rows:
            selected = rows[: options.repeats]
            print(
                json.dumps(
                    {
                        "summary": side,
                        "row": options.row,
                        **(
                            {"spelling": options.spelling, "source": selected[0]["source"]}
                            if options.row == "stored"
                            else {}
                        ),
                        "n": len(selected),
                        "median_seconds": median(row["seconds"] for row in selected),
                        "max_rss_bytes": max(row["rss_bytes"] for row in selected),
                    }
                ),
                flush=True,
            )


def campaign(options: argparse.Namespace) -> None:
    source = options.source
    if options.row == "stored":
        sources = (options.reference, source) if options.reference else (source,)
        for selected in sources:
            with TemporaryDirectory(dir=options.directory) as directory:
                archive = Path(directory) / "fabric.stored"
                sizes = run_worker(options, selected, archive=archive, command="save")
                print(
                    json.dumps({"spelling": options.spelling, "source": str(selected), **sizes}), flush=True
                )
                for path in (None, archive):
                    print(json.dumps(run_worker(options, selected, archive=path, verify=True)), flush=True)
                if not options.verify:
                    model_file(options.directory, options.size, options.spelling).read_bytes()
                    archive.read_bytes()
                    pair = [("yaml", selected, None), ("archive", selected, archive)]
                    measure(options, pair * options.repeats + pair[:1])
        return
    if options.verify:
        print(json.dumps(run_worker(options, source, verify=True)), flush=True)
        if options.reference:
            print(json.dumps(run_worker(options, options.reference, verify=True)), flush=True)
        return
    for path in paths(options.directory, options.size, options.row):
        path.read_bytes()
    if options.reference:
        pair = [("A", options.reference, None), ("B", source, None)]
        measure(options, pair * options.repeats + pair[:1])
    else:
        measure(options, [("B", source, None)] * options.repeats)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("campaign", "worker", "oracle", "save"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("row", choices=ROWS)
    parser.add_argument("--size", choices=SIZES, default="large")
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--spelling", choices=("blocks", "records"), default="blocks")
    parser.add_argument("--archive", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--gc-off", action="store_true")
    parser.add_argument("--repeats", type=int, default=5)
    options = parser.parse_args()
    if options.repeats < 1:
        parser.error("repeats must be positive")
    if options.command == "save" and (options.row != "stored" or options.archive is None):
        parser.error("save requires the stored row and an archive path")
    if options.archive is not None and (options.row != "stored" or options.command not in {"save", "worker"}):
        parser.error("an archive path is used only by a stored worker")
    if options.row in VIEW_PINS and options.size != "large":
        parser.error("view workloads use the pinned large fabric dimensions")
    if options.row in {"range", "rule"} and options.size != "large":
        parser.error("the range rule is pinned to the large fabric")
    if options.row.startswith("wide-") and int(options.row.split("-")[1]) > SIZES[options.size]["pods"]:
        parser.error("the fabric has fewer pods than this width")
    if options.command == "oracle":
        if options.row in VIEW_PINS:
            print("sha256:" + VIEW_PINS[options.row])
        else:
            print(digest(expected(options.size, options.row, spelling=options.spelling)))
    elif options.command in {"worker", "save"}:
        model_process(options)
    else:
        campaign(options)


if __name__ == "__main__":
    main()
