"""Discovery of the available sources.

Sources are found by importing every module in `data_ingest.sources` and
collecting the concrete Source subclasses, so adding a source is a matter of
dropping a file in that package. Nothing has to be registered by hand, which
is the point: a list you must remember to update is a list that goes stale.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from typing import Dict, List, Tuple

from .core.source import Source
from . import sources as sources_package


def _discover() -> Dict[str, Source]:
    found: Dict[str, Source] = {}
    for module_info in pkgutil.iter_modules(sources_package.__path__):
        if module_info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{sources_package.__name__}.{module_info.name}")
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if not issubclass(obj, Source) or obj is Source or inspect.isabstract(obj):
                continue
            if obj.__module__ != module.__name__:
                continue  # imported, not defined here
            instance: Source = obj()
            if instance.name in found:
                raise RuntimeError(
                    f"Two sources claim the name {instance.name!r}: "
                    f"{type(found[instance.name]).__name__} and {obj.__name__}"
                )
            found[instance.name] = instance
    return found


def all_sources() -> List[Source]:
    return sorted(_discover().values(), key=lambda s: s.name)


def dag_units() -> List[Tuple[str, List[Source]]]:
    """What each Airflow DAG runs: a batch's sources together, in the order
    their inputs need (`Source.batch`), every other source alone. Named
    after the batch or the source. A manual source (no schedule and no
    inputs, see `Source.schedule`) has none."""
    from .core.runner import run_order

    units: Dict[str, List[Source]] = {}
    for source in all_sources():
        if source.schedule is None and not source.inputs:
            continue
        units.setdefault(source.batch or source.name, []).append(source)
    for name, members in units.items():
        if len(members) > 1 and len({(s.schedule, s.schedule_timezone, tuple(s.inputs)) for s in members}) > 1:
            raise RuntimeError(f"The sources of batch {name!r} do not share one schedule: "
                               + ", ".join(f"{s.name} {s.schedule!r}" for s in members))
    return sorted(((name, run_order(members)) for name, members in units.items()), key=lambda unit: unit[0])


def get_source(name: str) -> Source:
    found = _discover()
    if name not in found:
        available = ", ".join(sorted(found)) or "none"
        raise KeyError(f"Unknown source {name!r}. Available: {available}")
    return found[name]
