# Materials and presets

!!! info "Status: partly implemented (Tasks 13, 14, 17, 23 done)"
    The material database and preset storage exist in the core library. There is no GUI or CLI for them yet, and the test grid and interval test are dialogs under Tools.

## Materials database

The material library maps **material x thickness x operation** to a recipe for a laser module. Open it with Ctrl+M.

- A **material** has a name, category (wood, acrylic, leather, paper and so on), thickness and notes.
- A **recipe** is a set of layer settings for one operation: `cut`, `score`, `fill` or `image`, for one laser profile (for example `atomstack-a5`, 5.5 W).
- You can search by text or category, apply a recipe to a layer, save a layer's current settings as a recipe, and import or export the library as JSON or CSV.

The database is created in your per-user data directory on first run.

### Seeded recipes are unverified

Kerf is planned to ship starting points for: basswood and plywood at 3 mm, MDF at 3 mm, cardboard, kraft paper, leather, black acrylic (engrave only), anodized aluminium (engrave), slate, and painted or coated tumblers (for rotary).

!!! warning "Treat every seeded recipe as a guess"
    Every seeded recipe is marked unverified. Materials differ between suppliers and your machine's power and focus may differ from the author's. Use a [test grid](#test-grid) on scrap first. A job that uses an unverified recipe shows the warning `UNVERIFIED_RECIPE`. When you have a result you trust, mark your recipe verified.

Importing a library keeps your existing rows when there is a conflict, unless you choose to overwrite.

## Layer presets

A preset is a named set of layer settings for one mode (`line`, `fill` or `image`). Names are unique within a mode. Use Layer panel, Presets to save, rename, delete and apply. Applying a preset copies the settings onto the layer; later edits to the preset do not change the layer. The command line has `kerf presets list|export|import`.

Recipes record where a layer's settings came from, but the layer's own settings are always what is burned.

## Test grid

The material test burns a grid of squares that varies **power** against **speed**, so you can pick the best pair.

- In the app: Tools, Material test grid. It adds the grid to the current document as one undo step; burn it through the normal job wizard.
- From the command line: `kerf testgrid --powers 10:100:10 --speeds ... -o grid.kerf`. The `--speeds` value takes the same kind of range as `--powers`; the plan does not give its exact form.
- A 5 x 5 grid makes 25 squares plus labels. The labels sit on a separate low-power layer. Each square uses exactly the power and speed it is labelled with.

Tools, Line interval test does the same for scanline spacing: one filled square per interval, labelled, at a speed and power you choose.

Run the grid on a scrap of the same material, same thickness, same focus setup, and with air assist as you will use it.

## Engrave then cut

A common workflow: engrave first, then cut the piece out, so the cut does not move the material before the engraving. Put the engraving layers before the cutting layers in the layer list. Tools, Engrave before cut does it for you (fill and image layers first, line layers last; one undo step).
