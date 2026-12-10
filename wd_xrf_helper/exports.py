"""Locate and transfer only the verified spectra from a Bruker save."""

import os
from pathlib import Path
import shutil
import stat
import xml.etree.ElementTree as ET

from .core import WorkflowError
from .watch_point import SpectrumFiles


def verify_saved_spectra(directory, name, count, *, first_number=1):
    files = SpectrumFiles(directory, name, count, first_number=first_number)
    files_found = files.current_files()
    if files_found.keys() != files.expected:
        raise WorkflowError(f"测点 {name} 的文件不完整，保留结果列表")
    for path in files_found.values():
        try:
            root = ET.parse(path).getroot()
        except (ET.ParseError, OSError) as exc:
            raise WorkflowError(f"{path.name} 无法读成 SPX，保留结果列表") from exc
        data = root.find("./ClassInstance[@Type='TRTSpectrum']")
        if root.tag != "TRTSpectrum" or data is None or not (data.findtext("Channels") or "").strip():
            raise WorkflowError(f"{path.name} 缺少 Bruker 光谱或通道数据，保留结果列表")
        native_name = data.get("Name", "")
        if native_name.casefold() != path.stem.casefold():
            raise WorkflowError(f"{path.name} 的 SPX 内部谱名为 {native_name!r}，请按原谱名导出，保留结果列表")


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


def move_saved_group(source, destination):
    directory = destination.directory
    if source == directory:
        return
    verify_saved_spectra(source, destination.name, destination.count, first_number=destination.first_number)
    source_files = SpectrumFiles(source, destination.name, destination.count,
                                 first_number=destination.first_number).current_files()
    destination.verify_empty()
    created = []
    try:
        for path in source_files.values():
            target = directory / path.name
            with path.open("rb") as original, target.open("xb") as copy:
                created.append(target)
                shutil.copyfileobj(original, copy)
        verify_saved_spectra(directory, destination.name, destination.count, first_number=destination.first_number)
    except (Exception, KeyboardInterrupt):
        for target in created:
            target.unlink()
        raise
    for path in source_files.values():
        try:
            path.unlink()
        except OSError as exc:
            print(f"目标目录已核验，源文件仍保留：{path}（{exc}）", flush=True)


