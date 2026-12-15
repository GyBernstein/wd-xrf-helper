"""Read actual stage coordinates from the visible Bruker device status row."""

from base64 import b64encode
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from .core import WorkflowError, decimal


_OCR_COMMAND = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$step = 'WinRT'
trap {
    [Console]::Error.WriteLine("$step - " + $_.Exception.GetBaseException().Message)
    exit 1
}
Add-Type -AssemblyName System.Runtime.WindowsRuntime

$fileType = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$streamType = [Windows.Storage.Streams.IRandomAccessStreamWithContentType, Windows.Storage.Streams, ContentType=WindowsRuntime]
$decoderType = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$transformType = [Windows.Graphics.Imaging.BitmapTransform, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$bitmapType = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$engineType = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$resultType = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime]
$languageType = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]

$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Length -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
function Wait-WinRt($operation, [Type]$type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($operation))
    $task.GetAwaiter().GetResult()
}

$step = 'OCR language'
$engine = $engineType::TryCreateFromLanguage($languageType::new('en-US'))
if ($null -eq $engine) { $engine = $engineType::TryCreateFromUserProfileLanguages() }
if ($null -eq $engine) { throw 'No Windows OCR language is installed.' }

$step = 'OpenReadAsync'
$file = Wait-WinRt ($fileType::GetFileFromPathAsync($env:WD_XRF_STAGE_STRIP)) $fileType
$stream = Wait-WinRt ($file.OpenReadAsync()) $streamType
$step = 'BitmapDecoder'
$decoder = Wait-WinRt ($decoderType::CreateAsync($stream)) $decoderType
$step = 'GetSoftwareBitmapAsync'
try {
    $scale = $transformType::new()
    $scale.ScaledWidth = $decoder.PixelWidth * 2
    $scale.ScaledHeight = $decoder.PixelHeight * 2
    $bitmap = Wait-WinRt ($decoder.GetSoftwareBitmapAsync(
        'Gray8', 'Ignore', $scale, 'IgnoreExifOrientation', 'DoNotColorManage'
    )) $bitmapType
} catch {
    $bitmap = Wait-WinRt ($decoder.GetSoftwareBitmapAsync()) $bitmapType
}
$step = 'RecognizeAsync'
$result = Wait-WinRt ($engine.RecognizeAsync($bitmap)) $resultType
[IO.File]::WriteAllText($env:WD_XRF_STAGE_RESULT, $result.Text, [Text.UTF8Encoding]::new($false))
"""

_COORDINATES = re.compile(r"(?<![A-Za-z])X\s*[:=]\s*(-?\d+\.\d{2,3})\s*(?:mm)?\s*"
                          r"Y\s*[:=]\s*(-?\d+\.\d{2,3})\s*(?:mm)?\s*"
                          r"Z\s*[:=]\s*(-?\d+\.\d{2,3})(?![\d.])", re.IGNORECASE | re.ASCII)


def parse_stage_position(text):
    matches = _COORDINATES.findall(text)
    return tuple(map(decimal, matches[0])) if len(matches) == 1 else None


def capture_strip(rect, path):
    import win32con
    import win32gui
    import win32ui

    left, top, right, bottom = rect
    width, height = right - left, bottom - top
    if width < 480 or not 14 <= height <= 45:
        raise WorkflowError("Stage 状态行的截图范围不匹配")
    screen = win32gui.GetDC(0)
    try:
        source = win32ui.CreateDCFromHandle(screen)
        drawing = source.CreateCompatibleDC()
        image = win32ui.CreateBitmap()
        try:
            image.CreateCompatibleBitmap(source, width, height)
            drawing.SelectObject(image)
            drawing.BitBlt((0, 0), (width, height), source, (left, top), win32con.SRCCOPY)
            image.SaveBitmapFile(drawing, str(path))
        finally:
            drawing.DeleteDC()
            if image.GetHandle():
                win32gui.DeleteObject(image.GetHandle())
    finally:
        win32gui.ReleaseDC(0, screen)


def read_stage_strip(rect):
    with TemporaryDirectory() as folder:
        path = Path(folder) / "stage.bmp"
        result = Path(folder) / "stage.txt"
        capture_strip(rect, path)
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        command = b64encode(_OCR_COMMAND.encode("utf-16-le")).decode("ascii")
        output = subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-OutputFormat", "Text", "-EncodedCommand", command],
            env=os.environ | {"WD_XRF_STAGE_STRIP": str(path), "WD_XRF_STAGE_RESULT": str(result)},
            capture_output=True,
            encoding="utf-8", errors="replace", timeout=6, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if output.returncode:
            raise WorkflowError(f"Windows 无法识别 Stage 状态行：{output.stderr.strip()[:240]}")
        if not result.is_file():
            raise WorkflowError("Windows OCR 未返回 Stage 识别结果")
        text = result.read_text(encoding="utf-8-sig").strip()
        position = parse_stage_position(text)
        if not position:
            raise WorkflowError(f"Stage 状态行未读到唯一的 X/Y/Z，OCR 返回 {text[:150]!r}")
        return position
