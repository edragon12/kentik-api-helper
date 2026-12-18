"""Regenerate tests/api_schemas.json from Kentik's public OpenAPI files (github.com/kentik/api-schema-public).

  git clone https://github.com/kentik/api-schema-public /tmp/schema-fresh
  py tests/extract_schemas.py /tmp/api-schema-public

The fake server validates every request body against these schemas, so a wrong or misspelled field name in the app
fails the tests (the real API silently ignores unknown JSON fields, which hides such bugs).
"""
import json
import os
import sys

SPECS = {
    "device": "gen/openapiv3/kentik/device/v202504beta2/device.swagger.json",
    "site": "gen/openapiv3/kentik/site/v202509/site.swagger.json",
    "label": "gen/openapiv3/kentik/label/v202210/label.swagger.json",
}
ROOTS = {   # request body schema used for each write call
    "device.create": ("device", "v202504beta2CreateDeviceRequest"),
    "device.update": ("device", "DeviceServiceUpdateDeviceBody"),
    "device.labels": ("device", "DeviceServiceUpdateDeviceLabelsBody"),
    "site.create": ("site", "v202509CreateSiteRequest"),
    "label.create": ("label", "v202210CreateLabelRequest"),
}


def main(root: str) -> None:
    out = {"_source": "kentik/api-schema-public openapiv3 (device v202504beta2, site v202509, label v202210)",
           "components": {}, "roots": {}}
    for key, rel in SPECS.items():
        with open(os.path.join(root, rel), encoding="utf-8") as f:
            out["components"][key] = json.load(f)["components"]["schemas"]
    for name, (spec, schema) in ROOTS.items():
        assert schema in out["components"][spec], schema
        out["roots"][name] = [spec, schema]
    dest = os.path.join(os.path.dirname(os.path.abspath(__file__)), "api_schemas.json")
    with open(dest, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, sort_keys=True)
    print("wrote", dest)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/api-schema-public")
