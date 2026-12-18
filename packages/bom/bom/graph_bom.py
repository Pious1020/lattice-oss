from collections import defaultdict
from typing import Sequence

from design_state.models import BOMItem, Component, Entity, InputArtifact

from .builder import SOURCE_BY_KIND, component_notes


def _notes_for_component(
    component: Component,
    inputs_by_id: dict[str, InputArtifact],
) -> str:
    input_provenance = None
    if component.geometry.kind == "step_ref" and component.geometry.input_artifact:
        input_artifact = inputs_by_id.get(component.geometry.input_artifact)
        if input_artifact is not None:
            input_provenance = input_artifact.provenance
    return component_notes(component, input_provenance=input_provenance)


def _notes_for_group(
    components: Sequence[Component],
    inputs_by_id: dict[str, InputArtifact],
) -> str:
    annotated = [
        (component.id, _notes_for_component(component, inputs_by_id))
        for component in components
    ]
    populated = [(component_id, notes) for component_id, notes in annotated if notes]
    if len(populated) == 1:
        return populated[0][1]
    return " | ".join(f"{component_id}: {notes}" for component_id, notes in populated)


def build_bom_from_state(entities: Sequence[Entity]) -> list[BOMItem]:
    components = [e for e in entities if isinstance(e, Component)]
    inputs_by_id = {
        entity.id: entity for entity in entities if isinstance(entity, InputArtifact)
    }

    fastener_groups = defaultdict(list)
    other_items = []

    for c in components:
        if c.kind == "fastener" and c.fastener:
            f = c.fastener
            key = (f.standard, f.thread, f.length_mm, f.head)
            fastener_groups[key].append(c)
        else:
            qty = 1.0
            desc = c.name
            other_items.append(
                BOMItem(
                    id=f"bom-{c.id}",  # temporary
                    component=c.id,
                    qty=qty,
                    description=desc,
                    source_kind=SOURCE_BY_KIND[c.kind],
                    mpn=c.source.get("mpn"),
                    vendor=c.source.get("vendor"),
                    notes=_notes_for_component(c, inputs_by_id),
                )
            )

    bom_items = list(other_items)

    for key, group in fastener_groups.items():
        if len(group) == 1:
            c = group[0]
            assert c.fastener is not None
            f = c.fastener
            desc = f"{f.thread}x{f.length_mm:g} {f.head} head screw, {f.standard}"
            bom_items.append(
                BOMItem(
                    id=f"bom-{c.id}",  # temporary
                    component=c.id,
                    qty=float(f.qty),
                    description=desc,
                    source_kind=SOURCE_BY_KIND[c.kind],
                    mpn=c.source.get("mpn"),
                    vendor=c.source.get("vendor"),
                    notes=_notes_for_component(c, inputs_by_id),
                )
            )
        else:
            group_sorted = sorted(group, key=lambda x: x.id)
            c = group_sorted[0]
            assert c.fastener is not None
            f = c.fastener
            desc = f"{f.thread}x{f.length_mm:g} {f.head} head screw, {f.standard}"
            total_qty = sum(float(gc.fastener.qty) for gc in group_sorted if gc.fastener)
            comp_ids = ",".join(gc.id for gc in group_sorted)
            bom_items.append(
                BOMItem(
                    id="bom-temp",  # temporary
                    component=comp_ids,
                    qty=total_qty,
                    description=desc,
                    source_kind=SOURCE_BY_KIND[c.kind],
                    mpn=c.source.get("mpn"),
                    vendor=c.source.get("vendor"),
                    notes=_notes_for_group(group_sorted, inputs_by_id),
                )
            )

    bom_items.sort(key=lambda x: x.description)

    for i, item in enumerate(bom_items):
        item.id = f"bom-{i:03d}"

    return bom_items


def validate_bom(entities: Sequence[Entity], bom_items: Sequence[BOMItem]) -> list[str]:
    problems = []

    fastener_components = {
        e.id: e for e in entities if isinstance(e, Component) and e.kind == "fastener"
    }

    comp_to_bom = {}
    for item in bom_items:
        cids = [c.strip() for c in item.component.split(",")]
        for cid in cids:
            comp_to_bom[cid] = (item, cids)

    for cid, comp in fastener_components.items():
        if cid not in comp_to_bom:
            problems.append(f"fastener component with no line: {cid}")
        else:
            item, cids = comp_to_bom[cid]
            if len(cids) == 1:
                # unmerged
                if comp.fastener and item.qty != float(comp.fastener.qty):
                    problems.append(f"line qty mismatch vs FastenerSpec.qty (for unmerged): {cid}")

    for item in bom_items:
        cids = [c.strip() for c in item.component.split(",")]
        if len(cids) > 1:
            # merged
            expected_sum = 0.0
            for cid in cids:
                if cid in fastener_components and fastener_components[cid].fastener:
                    expected_sum += float(fastener_components[cid].fastener.qty)
            if item.qty != expected_sum:
                problems.append(f"merged-line qty != sum for {item.component}")

    return problems
