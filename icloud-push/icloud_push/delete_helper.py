"""PhotoKit batch deletion, run as its own process by photos.py (it blocks until macOS's confirmation dialog is
answered, which ui/confirm_delete.js does meanwhile). Reads a JSON list of Photos uuids on stdin.
Deleted items go to Recently Deleted (30 days), in iCloud too. Exit 0: PhotoKit reported success."""
import json
import sys


def main() -> int:
    uuids = json.load(sys.stdin)
    if not isinstance(uuids, list) or not uuids or not all(isinstance(u, str) and u for u in uuids):
        print("expected a non-empty JSON list of uuids", file=sys.stderr)
        return 2
    from Photos import PHAsset, PHAssetChangeRequest, PHPhotoLibrary  # pyobjc-framework-Photos (macOS)
    read_write = 2  # PHAccessLevelReadWrite
    if PHPhotoLibrary.authorizationStatusForAccessLevel_(read_write) != 3:  # PHAuthorizationStatusAuthorized
        print("no Photos read/write permission (System Settings → Privacy & Security → Photos)", file=sys.stderr)
        return 3
    ids = [u if "/" in u else f"{u}/L0/001" for u in uuids]  # osxphotos uuid → PhotoKit localIdentifier
    found = PHAsset.fetchAssetsWithLocalIdentifiers_options_(ids, None)
    if found.count() != len(ids):
        print(f"PhotoKit found {found.count()} of {len(ids)} items; nothing deleted", file=sys.stderr)
        return 4
    ok, err = PHPhotoLibrary.sharedPhotoLibrary().performChangesAndWait_error_(
        lambda: PHAssetChangeRequest.deleteAssets_(found), None)
    if not ok:
        print(f"PhotoKit refused: {err}", file=sys.stderr)
        return 5
    print(json.dumps({"deleted": len(ids)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
