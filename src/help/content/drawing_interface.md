# Drawing Interface

The Drawing Interface is where you work with PDF drawings to define spaces and HVAC components.

## Drawing Tools

- **Select/Edit** (V): Select, move and edit elements
- **Component** (C): Place equipment (AHUs, VAVs, diffusers, etc.) with one click. The arrow on the button picks the type.
- **Duct** (D): Drag from one component to another to draw a duct run
- **Room** (R) and **Room (polygon)** (P): Outline spaces
- **Measure** (M) and **Noise Src** (N)

The colored label on the drawing names the active tool. Press Esc to cancel what you are drawing.

## Workflow

1. **Set the scale** using the calibration tool (📏)
2. **Draw spaces** using rectangle or polygon tools
3. **Place components** for HVAC equipment
4. **Connect them with ducts** to define duct paths

## Navigation

- Scroll wheel to move up/down, Shift + scroll wheel to move sideways
- Ctrl + scroll wheel (Cmd on macOS) to zoom around the cursor
- Hold the middle mouse button and drag to pan
- Use page controls to navigate multi-page PDFs

---

## Controls

### rectangle_tool
**Rectangle Tool**

Click and drag to draw rectangular room boundaries.

After drawing, right-click to:
- Create a new space
- Link to an existing space
- Set room properties

### polygon_tool
**Polygon Tool**

Click to place points, double-click to complete the polygon.

Use for irregularly-shaped rooms that can't be represented by simple rectangles.

### component_tool
**Component Tool**

Click to place HVAC components on the drawing.

Components include:
- Air Handling Units (AHUs)
- Diffusers and Grilles
- Silencers
- Elbows and Transitions

### segment_tool
**Duct Tool**

Press on a component, drag to another component and release. Green means the duct will connect, red means the end is loose.

Ducts have:
- Length (calculated from scale)
- Duct dimensions
- Lining properties
- Fittings (elbows, branches, etc.)

### calibrate_scale
**Calibrate Scale**

Use this tool to set the drawing scale:

1. Click "Calibrate Scale" in the Tools menu
2. Draw a line on a known dimension
3. Enter the actual dimension in feet
4. The scale will be calculated automatically

### paths_list
**Paths List**

Shows all HVAC paths defined on this drawing.

- Check/uncheck to show/hide path overlays
- Double-click to edit path details

### spaces_list
**Spaces List**

Shows all spaces associated with this drawing.

- Check/uncheck to show/hide space boundaries
- Double-click to edit space properties
