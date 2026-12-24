"""Encrypted input extensions supported by the packaged Unlock Music CLI."""
QQ_EXTENSIONS = {
    ".qmc0", ".qmc2", ".qmc3", ".qmc4", ".qmc6", ".qmc8", ".qmcflac", ".qmcogg",
    ".mflac", ".mflac0", ".mflac1", ".mflac2", ".mflaca", ".mflach", ".mflacl", ".mflacm",
    ".mgg", ".mgg0", ".mgg1", ".mgg2", ".mgga", ".mggh", ".mggl", ".mggm",
    ".mmp4", ".tkm", ".tm0", ".tm2", ".tm3", ".tm6",
    ".bkcmp3", ".bkcm4a", ".bkcflac", ".bkcwav", ".bkcape", ".bkcogg", ".bkcwma",
    ".666c6163", ".6d3461", ".6d7033", ".6f6767", ".776176",
}
NETEASE_EXTENSIONS = {".ncm"}
KUGOU_EXTENSIONS = {".kgm", ".kgma", ".vpr", ".kgg", ".kgm.flac", ".vpr.flac"}
ENCRYPTED_EXTENSIONS = QQ_EXTENSIONS | NETEASE_EXTENSIONS | KUGOU_EXTENSIONS


def encrypted_extension(filename: str) -> str | None:
    lower = filename.lower()
    for compound in (".kgm.flac", ".vpr.flac"):
        if lower.endswith(compound):
            return compound
    suffix = "." + lower.rsplit(".", 1)[-1] if "." in lower else ""
    return suffix if suffix in ENCRYPTED_EXTENSIONS else None
