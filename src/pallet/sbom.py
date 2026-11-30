"""SPDX 2.3 software bill of materials for a Pallet image.

Every file in the image is listed with its SHA-1 and SHA-256. Files copied
from the QNX SDP are grouped under the SDP package that installed them, with
the exact package version from the Software Center metadata
(``.packages/metadata/<id>/<version>/assets.list``), for example
``com.qnx.qnx800.target.base 8.0.6.00398T202611040724L``. That answers
"which QNX patch level is inside this container?" without the SDP at hand.
"""

from __future__ import annotations

import hashlib
import re
import time

from . import __version__
from .build import Layout
from .oci import ImageInfo, source_date_epoch
from .sdp import Sdp


def _id(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9.-]", "-", text)


def make_sbom(layout: Layout, info: ImageInfo, sdp: Sdp | None = None) -> dict:
    """SPDX 2.3 JSON document (a dict) describing the image written as ``info``."""
    created = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(source_date_epoch()))
    image_id = "SPDXRef-Image"
    packages = [{
        "SPDXID": image_id,
        "name": info.ref,
        "versionInfo": info.manifest_digest,
        "primaryPackagePurpose": "CONTAINER",
        "downloadLocation": "NOASSERTION",
        "filesAnalyzed": False,
        "licenseConcluded": "NOASSERTION",
        "licenseDeclared": "NOASSERTION",
        "copyrightText": "NOASSERTION",
        "comment": f"QNX container image for {layout.arch}"
                   + (f", built from QNX SDP {sdp.nto_version} ({sdp.baseline()})" if sdp else ""),
    }]
    files, relationships = [], [{"spdxElementId": "SPDXRef-DOCUMENT", "relationshipType": "DESCRIBES",
                                 "relatedSpdxElement": image_id}]
    seen_packages: dict[str, str] = {}
    for n, e in enumerate(x for x in layout.entries if x.kind == "file"):
        data = e.source.read_bytes()
        fid = f"SPDXRef-File-{n}-{_id(e.path.rsplit('/', 1)[-1])}"
        files.append({
            "SPDXID": fid,
            "fileName": "." + e.path,
            "checksums": [{"algorithm": "SHA1", "checksumValue": hashlib.sha1(data).hexdigest()},
                          {"algorithm": "SHA256", "checksumValue": hashlib.sha256(data).hexdigest()}],
            "licenseConcluded": "NOASSERTION",
            "copyrightText": "NOASSERTION",
            "comment": f"{e.origin or 'image'}: {e.reason}" if e.reason else (e.origin or "image"),
        })
        owner = image_id
        if e.package is not None:
            owner = seen_packages.get(e.package.id)
            if owner is None:
                owner = seen_packages[e.package.id] = f"SPDXRef-Package-{_id(e.package.id)}"
                packages.append({
                    "SPDXID": owner,
                    "name": e.package.id,
                    "versionInfo": e.package.version,
                    "supplier": "Organization: BlackBerry QNX",
                    "downloadLocation": "NOASSERTION",
                    "filesAnalyzed": False,
                    "licenseConcluded": "NOASSERTION",
                    "licenseDeclared": "NOASSERTION",
                    "copyrightText": "NOASSERTION",
                    "externalRefs": [{"referenceCategory": "PACKAGE-MANAGER", "referenceType": "purl",
                                      "referenceLocator": f"pkg:generic/qnx/{e.package.id}@{e.package.version}"}],
                })
                relationships.append({"spdxElementId": image_id, "relationshipType": "CONTAINS",
                                      "relatedSpdxElement": owner})
        relationships.append({"spdxElementId": owner, "relationshipType": "CONTAINS", "relatedSpdxElement": fid})

    return {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": f"{info.ref} ({layout.arch})",
        "documentNamespace": f"https://spdx.org/spdxdocs/pallet/{_id(info.ref)}-{layout.arch}-{info.manifest_digest[7:]}",
        "creationInfo": {"created": created, "creators": [f"Tool: pallet-{__version__}"]},
        "packages": packages,
        "files": files,
        "relationships": relationships,
    }
