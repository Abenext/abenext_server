"""Central operator CLI key setup. Review branch only; no activation or key export."""
import base64
import os
import stat
from pathlib import Path

def initialize_key(private):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding,PrivateFormat,PublicFormat,NoEncryption
    private=Path(private)
    if private.is_symlink() or not private.is_dir():
        raise ValueError("Expected protected site-private directory")
    path=private/"engage-central-signing.key"
    try:
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd,"wb") as stream:
            stream.write(Ed25519PrivateKey.generate().private_bytes(Encoding.Raw,PrivateFormat.Raw,NoEncryption()))
            stream.flush()
            os.fsync(stream.fileno())
        dirfd=os.open(private,os.O_DIRECTORY|os.O_RDONLY)
        try:os.fsync(dirfd)
        finally:os.close(dirfd)
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        st=os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_mode&0o077 or st.st_size!=32:
            raise ValueError("Existing key invalid; operator recovery required; never overwrite")
        key=Ed25519PrivateKey.from_private_bytes(stream.read(33))
    return base64.b64encode(key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)).decode("ascii")

def provision(confirmation=None):
    """bench execute only, not whitelisted. Does not enable the grant endpoint."""
    import frappe
    frappe.only_for("System Manager")
    if confirmation!="PROVISION_ENGAGE_CENTRAL_SIGNING_KEY":
        raise ValueError("Explicit central operator authorization required")
    return {"public_key":initialize_key(frappe.get_site_path("private")),"grant_api_enabled":frappe.conf.get("abenext_engage_grant_api_enabled")==1}
