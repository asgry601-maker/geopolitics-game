# Globe D — clean rebuild specification

This branch starts a completely new globe renderer. The previous globe implementation is reference material only; none of its rendering, polygon layering, hit-testing, color, or selection code is reused.

## Visual target
- A clean spherical Earth with dark navy ocean and clearly separated land masses.
- Country fills use restrained, distinct strategic-map colors.
- Country and region boundaries are thin, dark, and legible.
- Regional divisions are deliberately simplified into large, readable polygon regions, matching the supplied visual reference rather than a dense administrative-boundary map.
- No decorative triangles, floating markers, raised country caps, or unrelated overlays.
- The globe remains visually stable when a country or region is selected; selection changes color only.

## Interaction model
- Every country is an independently selectable geographic feature.
- When a country is active, each of its displayed region polygons is independently selectable.
- A click must resolve to the exact feature under the pointer. Dragging to rotate the globe must never select a feature.
- Selection is represented by a fill-color change only. It must not change polygon altitude or geometry.
- Region identity and source properties remain attached to each feature for the existing country/region information panels.

## Engineering constraints
- Preserve the existing game dashboard, game state, country data, and Python API.
- Build the renderer in isolated new files and integrate only after standalone validation.
- Reuse source geographic data where appropriate, but rebuild geometry, rendering, and hit-testing from first principles.
- Support the project's legacy browser environment and WebGL 1 / Three.js r126. Avoid modern syntax and expensive per-frame geometry rebuilds.
- Keep draw calls, vertex counts, and memory use suitable for the project's low-end target hardware.

## Implementation stages
1. Inspect and normalize country and region source geometry.
2. Build a standalone sphere renderer and test ocean, land silhouettes, and camera controls.
3. Build polygon geometry so each region is a real independent selectable surface, with no overlapping duplicate country caps.
4. Add color-only country/region selection and reliable pointer hit testing.
5. Validate antimeridian handling, holes, multipolygons, and drag-vs-click behavior.
6. Integrate with the game dashboard without changing unrelated UI or simulation logic.
7. Test on the target legacy browser/GPU before replacing the old globe entry point.

The existing renderer is intentionally not modified by this specification commit.
