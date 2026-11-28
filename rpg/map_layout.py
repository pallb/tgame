from collections import defaultdict

from rich.cells import cell_len
from rich.text import Text
from textual.geometry import Region

from .engine import Pack, State


# A cell's glyph is indexed by the directions in which its line continues.
UP, RIGHT, DOWN, LEFT = 1, 2, 4, 8
LINE_GLYPHS = " ╵╶└╷│┌├╴┘─┴┐┤┬╪"


def generated_map(pack: Pack, state: State, visited: frozenset[str]) -> tuple[Text, dict[str, Region]]:
    neighbors: dict[str, dict[str, None]] = {key: {} for key in pack.locations}
    links: dict[tuple[str, str], set[tuple[str, str]]] = {}
    for source, destinations in pack.map_connections().items():
        for destination in destinations:
            neighbors[source][destination] = neighbors[destination][source] = None
            links.setdefault(tuple(sorted((source, destination))), set()).add((source, destination))

    # Breadth-first layers keep every exit in the same or an adjacent row.
    layers: list[list[str]] = []
    depth: dict[str, int] = {}
    for root in (pack.start, *pack.locations):
        if root in depth:
            continue
        layer = [root]
        depth[root] = len(layers)
        while layer:
            layers.append(layer)
            next_layer = []
            for key in layer:
                for neighbor in neighbors[key]:
                    if neighbor not in depth:
                        depth[neighbor] = len(layers)
                        next_layer.append(neighbor)
            layer = next_layer

    labels = {}
    widths = {}
    for key, location in pack.locations.items():
        marker = "@" if key == state.location else "●" if key in visited else "?"
        label = location.get("map_label", location["name"])
        labels[key] = f"{marker} {label}"
        # Leave room for separate connectors on the top and bottom of each label.
        widths[key] = max(cell_len(labels[key]) + 2, 2 * len(neighbors[key]) + 3)

    gap = 4
    layer_widths = [sum(widths[key] for key in layer) + gap * (len(layer) - 1) for layer in layers]
    canvas_width = max(layer_widths)
    columns = {}
    for layer, width in zip(layers, layer_widths):
        column = (canvas_width - width) // 2
        for key in layer:
            columns[key] = column
            column += widths[key] + gap

    # Each link runs down to a lane between rows and across to the other label.
    # Independent lanes keep horizontal runs from merging or covering labels.
    lanes: list[list[list[tuple[int, int]]]] = [[] for _ in layers]
    used_ports: list[set[int]] = [set() for _ in layers]
    routes = []

    def port(key: str, level: int, target: int, offset: int) -> int:
        start = columns[key]
        center = start + widths[key] // 2
        preferred = center + offset * ((target > center) - (target < center))
        choices = range(start + 1, start + widths[key] - 1)
        column = min(choices, key=lambda x: (x in used_ports[level], abs(x - preferred), abs(x - target)))
        used_ports[level].add(column)
        return column

    for (first, second), exits in links.items():
        first, second = sorted((first, second), key=lambda key: (depth[key], columns[key]))
        level = depth[first]
        same_row = depth[second] == level
        center = columns[second] + widths[second] // 2
        offset = 2 if same_row else 1
        start_x = port(first, level, center, offset)
        if not same_row and center == start_x:
            end_x = start_x
        else:
            end_x = port(second, level, start_x, offset)
        left, right = sorted((start_x, end_x))
        lane_index = next((index for index, lane in enumerate(lanes[level])
                           if all(right < start or left > end for start, end in lane)), len(lanes[level]))
        if lane_index == len(lanes[level]):
            lanes[level].append([])
        lanes[level][lane_index].append((left, right))
        routes.append((first, second, start_x, end_x, lane_index, exits))

    rows = [0]
    for lane in lanes:
        rows.append(rows[-1] + len(lane) + 3)

    strokes: dict[tuple[int, int], int] = defaultdict(int)
    symbols = {}
    locked_routes = []

    def draw(start_x: int, start_y: int, end_x: int, end_y: int) -> None:
        if start_y == end_y:
            for x in range(min(start_x, end_x), max(start_x, end_x)):
                strokes[x, start_y] |= RIGHT
                strokes[x + 1, start_y] |= LEFT
        else:
            for y in range(min(start_y, end_y), max(start_y, end_y)):
                strokes[start_x, y] |= DOWN
                strokes[start_x, y + 1] |= UP

    for first, second, start_x, end_x, lane_index, exits in routes:
        if first not in visited and second not in visited:
            continue
        start_y, end_y = rows[depth[first]], rows[depth[second]]
        lane_y = start_y + lane_index + 2
        draw(start_x, start_y, start_x, lane_y)
        draw(start_x, lane_y, end_x, lane_y)
        draw(end_x, lane_y, end_x, end_y)
        if len(exits) == 1 and first != second:
            _, destination = next(iter(exits))
            x, y = (start_x, start_y) if destination == first else (end_x, end_y)
            symbols[x, y + (1 if y < lane_y else -1)] = "↑" if y < lane_y else "↓"
        if any((gate := pack.gates.get(exit)) is not None and gate not in state.flags for exit in exits):
            left, right = sorted((start_x, end_x))
            locked_routes.append([(x, lane_y) for x in range(left, right + 1)] + [
                (start_x, y) for y in range(start_y + 1, lane_y)
            ] + [(end_x, y) for y in range(min(lane_y, end_y) + 1, max(lane_y, end_y))])

    for candidates in locked_routes:
        point = next((point for point in candidates if strokes[point] in (UP | DOWN, LEFT | RIGHT)
                      and point not in symbols), candidates[len(candidates) // 2])
        symbols[point] = "×"

    canvas = [[" "] * canvas_width for _ in range(rows[-2] + len(lanes[-1]) + 2)]
    for (x, y), directions in strokes.items():
        canvas[y][x] = LINE_GLYPHS[directions]
    for (x, y), symbol in symbols.items():
        canvas[y][x] = symbol
    for key, label in labels.items():
        x, y = columns[key], rows[depth[key]]
        padding = widths[key] - cell_len(label) - 2
        node = "[" + " " * (padding // 2) + label + " " * (padding - padding // 2) + "]"
        canvas[y][x:x + widths[key]] = [node] + [""] * (widths[key] - 1)

    return (Text("\n".join("".join(row).rstrip() for row in canvas).rstrip(), no_wrap=True),
            {key: Region(columns[key], rows[depth[key]], widths[key], 1) for key in labels})
