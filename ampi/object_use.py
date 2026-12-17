"""What each labelled object of a print takes from each filament, layer by layer.

A print can leave objects out (Bambu Lab's skip_objects, Klipper's EXCLUDE_OBJECT). The grams the slicer names for the
file still count them, so after such a print the hub takes off what the objects left out would have used after the
layer at which AMPI saw them skipped. That layer itself is charged: the printer may have printed the object there
before the skip, and a spool that shows a little less than it holds is the safer error.

Layers are counted as the printer reports them, so the file's own markers decide: Bambu Studio's "M73 L<n>" (the
printer's layer_num) and "SET_PRINT_STATS_INFO CURRENT_LAYER=<n>" (Moonraker's current_layer); without them the
slicer's layer-change comments, the first one being layer 1. Filament is counted net, as the slicer counts it: a
retraction cancels the move that undoes it. Object names are compared in capitals, as Klipper reports them.

A print that was cancelled is charged the same way: what its file takes up to the layer it stopped on. The printer's
progress is no measure of that: the slicer's M73 counts the start sequence's time (levelling, nozzle wipe), so a small
print on a Bambu X1C reports half its progress before the first layer."""

from __future__ import annotations


def object_key(name: str) -> str:
    """The name of an object as the printer reports it: Klipper keeps names in capitals and without quotes."""
    return name.strip().strip("'\"").upper()


class ObjectUse:
    """Filament (mm, net) of every tool in the whole file and per layer, and of every labelled object per layer."""

    __slots__ = ("total", "layers", "objects")

    def __init__(self) -> None:
        self.total: dict[int, float] = {}
        self.layers: dict[int, dict[int, float]] = {}                  # tool → layer → mm, objects or not
        self.objects: dict[str, dict[int, dict[int, float]]] = {}      # object → tool → layer → mm

    def add(self, obj: str | None, tool: int, layer: int, mm: float) -> None:
        """One move of the file: mm of filament of a tool, inside an object (obj, as object_key gives it, worked out
        once per object rather than per move) or outside of all (None)."""
        self.total[tool] = self.total.get(tool, 0.0) + mm
        per_layer = self.layers.setdefault(tool, {})
        per_layer[layer] = per_layer.get(layer, 0.0) + mm
        if obj is not None:
            layers = self.objects.setdefault(obj, {}).setdefault(tool, {})
            layers[layer] = layers.get(layer, 0.0) + mm

    def left_out(self, skipped: dict[str, int | None], end_layer: int | None = None) -> dict[int, float]:
        """The share (0–1) of each tool's filament that the skipped objects did not use: their layers after the one
        at which each was seen skipped, up to end_layer (the last layer of a print that stopped early; None: the print
        ran to its end). An object whose layer is unknown (None), or that the file does not label, is charged."""
        saved: dict[int, float] = {}
        for obj, seen in skipped.items():
            if seen is None:
                continue
            for tool, layers in self.objects.get(object_key(str(obj)), {}).items():
                mm = sum(v for layer, v in layers.items() if layer > seen and (end_layer is None or layer <= end_layer))
                if mm > 0:
                    saved[tool] = saved.get(tool, 0.0) + mm
        return {tool: min(1.0, mm / self.total[tool]) for tool, mm in saved.items() if self.total.get(tool, 0.0) > 0}

    def printed_share(self, end_layer: int) -> dict[int, float]:
        """The share (0–1) of each tool's filament that a print which stopped at end_layer used: everything up to that
        layer, the start sequence before layer 1 (purge line) included. The layer it stopped on counts in full, as in
        left_out: the printer may have finished it."""
        return {tool: min(1.0, max(0.0, sum(mm for layer, mm in self.layers.get(tool, {}).items()
                                            if layer <= end_layer) / total))
                for tool, total in self.total.items() if total > 0}
