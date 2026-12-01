import runpy
from pathlib import Path


def test_shared_resource_catalog_selfcheck():
    runpy.run_path(
        str(Path(__file__).parents[1] / "shared_resources/catalog.py"), run_name="__main__"
    )
