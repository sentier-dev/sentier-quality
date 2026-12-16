# sentier-quality

Inventory and mapping quality measured from the evidence a project supplies. A project's
adapter reads its own records and registers criteria; this package gives it:

- a result contract: each criterion returns a result whose verdict rests on recorded
  observations, or an explicit absence;
- a weighted standing per object, from rules the project keeps in a JSON file;
- a comparison of a quality document with a pinned baseline, which refuses a comparison
  it cannot make;
- draft Environmental Footprint ratings of representativeness, validity, precision and
  included datasets (JRC142199). Only a reviewer assigns the final rating;
- checks of the P5/P95 uncertainty bands on the exchanges an inventory delivers.

It holds no data and reads no database: the project supplies the evidence, the criteria,
the weights and the decision to pin a new baseline. See
[docs/inventory-quality.md](docs/inventory-quality.md).

Standard library only, Python 3.10 or newer. Install it at a commit:

    uv pip install "sentier-quality @ git+https://github.com/sentier-dev/sentier-quality@<commit>"

It was `sentier_diagnostics.quality` (sentier-diagnostics #49) and moved here because
sentier-diagnostics counts what changed between results and does not score. Code that
imported `sentier_diagnostics.quality` imports `sentier_quality`; the modules and names are
the same.

Licence: MIT, see [LICENSE](LICENSE); the parts adapted from lci-workbench are under
Apache-2.0, see [LICENSE-APACHE](LICENSE-APACHE) and [NOTICE](NOTICE).
