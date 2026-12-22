"""Locate and transfer only the verified spectra from a Bruker save."""

import os
from pathlib import Path
import re
import shutil
import stat
import xml.etree.ElementTree as ET

from .core import WorkflowError, decimal, identifier
from .watch_point import SpectrumFiles, wait_stable


def verify_spectrum(path, original_name):
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as exc:
        raise WorkflowError(f"{path.name} 无法读成 SPX，保留源数据") from exc
    data = root.find("./ClassInstance[@Type='TRTSpectrum']")
    if root.tag != "TRTSpectrum" or data is None or not (data.findtext("Channels") or "").strip():
        raise WorkflowError(f"{path.name} 缺少 Bruker 光谱或通道数据")
    if (native_name := data.get("Name", "")).casefold() != original_name.casefold():
        raise WorkflowError(f"{path.name} 的 SPX 内部谱名为 {native_name!r}，预期 {original_name!r}")
    return data.findtext(".//ClassInstance[@Type='TRTREMHeader']/StageX")


def verified_group(files, *, expected_x=None):
    paths = files.current_files()
    if paths.keys() != files.expected:
        raise WorkflowError(f"测点 {files.name} 的文件不完整，保留源数据")
    for path in paths.values():
        x = verify_spectrum(path, path.stem)
        if expected_x is not None and x is not None and abs(decimal(x) - expected_x) > decimal("0.01"):
            raise WorkflowError(f"{path.name} 的 StageX={x} 与补存起点 X={expected_x} 不符，"
                                "保留文件及列表，不自动移动")
    return paths.values()


def verify_saved_spectra(directory, name, count, *, first_number=1):
    verified_group(SpectrumFiles(directory, name, count, first_number=first_number))


def find_point_directory(search_root, files, *, require_empty=False):
    def raise_on_walk_error(error):
        raise error

    directory = None
    for parent, subdirs, names in os.walk(search_root, onerror=raise_on_walk_error):
        folder = Path(parent)
        subdirs[:] = [name for name in subdirs if not (
            (folder / name).is_symlink() or
            getattr((folder / name).lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        )]
        matches = [name for name in names if files.pattern.fullmatch(name)]
        if not matches:
            continue
        if require_empty:
            raise WorkflowError(f"备用搜索范围已有本点文件：{folder / matches[0]}。请核对旧结果或使用新点号")
        if directory is not None:
            raise WorkflowError(f"本点光谱出现在多个目录：{directory}、{folder}")
        directory = folder
    return directory


def transfer_verified_spectra(paths):
    created = []
    try:
        for path, target in paths:
            with path.open("rb") as original, target.open("xb") as copy:
                created.append(target)
                shutil.copyfileobj(original, copy)
        for path, target in paths:
            verify_spectrum(target, path.stem)
    except (Exception, KeyboardInterrupt):
        for target in created:
            target.unlink()
        raise
    for path, _ in paths:
        try:
            path.unlink()
        except OSError as exc:
            print(f"目标目录已核验，源文件仍保留：{path}（{exc}）", flush=True)


def move_saved_group(source, destination):
    if source == destination.directory:
        return
    sources = verified_group(SpectrumFiles(source, destination.name, destination.count,
                                          first_number=destination.first_number))
    destination.verify_empty()
    transfer_verified_spectra([(path, destination.directory / path.name) for path in sources])


def archive_directory(root, material, point):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", point):
        raise WorkflowError(f"点位名称无效：{point!r}")
    directory = root.resolve(strict=True) / identifier(material) / point
    if directory.resolve() != directory:
        raise WorkflowError(f"归档目录通过链接重定向：{directory}")
    return directory


def archive_saved_group(files, directory):
    sources = verified_group(files)
    paths = [(path, directory / f"{directory.name}-{files.pattern.fullmatch(path.name)[1]}.spx")
             for path in sources]
    directory.mkdir(parents=True, exist_ok=False)
    try:
        transfer_verified_spectra(paths)
    except (Exception, KeyboardInterrupt):
        if not any(directory.iterdir()):
            directory.rmdir()
        raise


def archive_existing_point(root, material, point, count, *, apply=False):
    """Recover one previously exported, material-prefixed point without opening Bruker."""
    destination = archive_directory(root, material, point)
    if destination.exists():
        raise WorkflowError(f"归档目录已存在：{destination}")
    if not 1 <= count <= 100:
        raise WorkflowError("每点次数必须为 1–100")
    files = SpectrumFiles(root, f"{material}-{point}", count)
    verified_group(files)
    print(f"{files.name} 共 {count} 份光谱，归档目标 {destination}。")
    if not apply:
        print("仅预览。加 --apply 后移动并按点位和次数重命名。")
        return
    if wait_stable(files.snapshot, 5, 1) is None:
        raise WorkflowError("光谱仍在写入或不可读，保留原文件")
    archive_saved_group(files, destination)
    print(f"已归档至 {destination}。")

