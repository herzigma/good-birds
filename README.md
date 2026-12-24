# Good Birds 🦅 📸

A blazing fast command-line tool to help bird photographers sort through bursts of RAW photos and automatically pick the sharpest shots.

## Features

- **Blazing Fast**: Uses the embedded JPEG thumbnail inside the RAW file for analysis. No slow RAW decoding required.
- **Smart Burst Detection**: Automatically groups photos taken within 1 second of each other.
- **Measured Sharpness**: Finds the bird and measures how many pixels of blur there are on it. Noise, contrast and brightness barely affect the result.
- **Clipping Tie-Break**: When photos are equally sharp, picks the one with the fewest blown highlights.
- **Automatic Rating**: Writes standard XMP star ratings directly to your files **and** generates XMP sidecar files (`.xmp`) for maximum compatibility with Lightroom, Adobe Bridge, Darktable, RawTherapee, RapidRaw, and other photo management software.
- **Standalone Binary**: Zero dependencies required if you download the Windows executable! ExifTool is bundled automatically inside the app.
- **Native Image Support**: Optionally process JPEGs, HEIFs, and WebP files alongside your RAW bursts natively, seamlessly avoiding duplicates.

## Standalone Executable (Windows)

The released `.exe` bundle for Windows is completely self-contained. **You do not need to install ExifTool or Python.**
ExifTool is bundled directly inside the executable and invoked automatically in the background to safely write ratings. Simply download the `.exe` and run it against your photo directories.

## macOS and Linux

For macOS and Linux users, Good Birds operates natively but requires **ExifTool** to be installed on your system since it cannot be pre-bundled into a single executable as cleanly as on Windows.

1. **Install ExifTool** via your package manager:
   - **macOS**: `brew install exiftool`
   - **Ubuntu/Debian**: `sudo apt install libimage-exiftool-perl`
2. **Run Good Birds** from source or build your own executable (see Development section). The application will automatically detect your system's `exiftool` installation and use it!

## How Ratings Work

Good Birds modifies the **metadata** of your original RAW files directly without altering the image data itself.

### What changes are made to the image files?

The tool uses the industry-standard ExifTool engine to write standard **XMP Star Ratings** (`XMP:Rating`) into the metadata headers of your RAW/CR2 files.
It also generates an **XMP sidecar file** (e.g., `IMG_1234.CR2.xmp`) next to each image, which is required by applications like Darktable, RawTherapee, and RapidRaw that read ratings from sidecar files rather than embedded metadata.

By default:

- The single "best" photo in each burst receives a **5-star** rating if it is sharp, or **3 stars** if it isn't. This includes photos that are alone in their burst.
- All other photos in the burst receive a **1-star** rating.
- Photos that **already have a rating** (embedded or in a sidecar) are left alone. Use `--overwrite-ratings` to replace those ratings, for example when re-running with different settings.
- Photos that can't be read, or have no detail to measure, are reported and not rated.

If a sidecar file already exists, only its rating is changed. Your Darktable or RapidRAW edits are kept.

### Using ratings in your photo editing software

Because Good Birds writes both embedded XMP ratings and sidecar files, stars are recognized by virtually all professional photo management software:

1. Run `good-birds` on your folder of RAW files.
2. Open that same folder in your editing software (e.g., **Adobe Lightroom Classic**, **Adobe Bridge**, **Capture One**, **Darktable**, **RawTherapee**, or **RapidRaw**).
3. The star ratings will automatically appear under your photo thumbnails.
4. **Filter your view** to show only 5-star photos! You can now instantly review the best, sharpest shots from every burst, and mass-delete the 1-star blurry duplicates if desired.

## Usage

```bash
# Basic usage
good-birds /path/to/your/photos

# Dry run (don't write actual ratings to files, just show what it would do)
good-birds /path/to/your/photos --dry-run --verbose

# Tweak the burst timeframe to 0.5s instead of 1.0s
good-birds /path/to/your/photos --burst-threshold 0.5

# Exclude non-RAW formats like standalone JPEGs or HEIF files
good-birds /path/to/your/photos --exclude-non-raw
```

### Options

| Option | Default | Description |
|--------|---------|-------------|
| `--burst-threshold` | `1.0` | Seconds between shots to still be considered part of the same burst. |
| `--max-blur` | 1/6000 of the diagonal | Most blur, in pixels, for a photo to count as sharp. The default is about 1.1 pixels for a 20 megapixel photo. |
| `--rating-best` | `5` | The XMP star rating to write to the best photo in each burst. |
| `--rating-soft` | `3` | The XMP star rating to write to the best photo in a burst if it is not sharp. |
| `--rating-rest` | `1` | The XMP star rating to write to all other photos in the burst. |
| `--dry-run` | `False` | Analyzes and scores photos but skips writing ratings via exiftool. |
| `--verbose` | `False` | Also show clipping for the best photo of every burst. With `--log`, the log file always lists the blur and clipping of every photo. |
| `--log` | `False` | Write detailed debug traces and errors into a local `good_birds.log` file in the scanned directory. |
| `--exclude-non-raw` | `False` | Only process explicit RAW files. Skip attempting to score JPEGs, HEIFs, or WebP files natively. |
| `--sidecar/--no-sidecar` | `True` | Write XMP sidecar files (`.xmp`) alongside images for Darktable, RawTherapee, and RapidRaw compatibility. Use `--no-sidecar` to disable. |
| `--rr-sidecar/--no-rr-sidecar` | `False` | Write RapidRAW sidecar files (`.rrdata`). New ones are only created for 5-star photos. |
| `--write-exif/--no-write-exif` | `True` | Write ratings into the image files themselves. Use `--no-write-exif` to only write sidecars. |
| `--overwrite-ratings` | `False` | Replace ratings that photos already have. By default, rated photos are left alone. |

## How it works

1. **Scanning**: Scans the provided directory for RAW files (supports CR2, CR3, NEF, ARW).
2. **Grouping**: Reads the ultra-precise `DateTimeOriginal` and `SubsecTimeOriginal` from the Exif headers. Groups files that have timestamps within the threshold (1s default) of each other.
3. **Extraction**: Uses `rawpy` to lift the embedded preview JPEG out of the RAW file.
4. **Scoring**:
   - **Where**: A small bundled model ([YOLOX-Tiny](https://github.com/Megvii-BaseDetection/YOLOX)) finds the bird, and blur is measured on it. If there are several birds, the one nearest the autofocus point counts. The model runs on your computer, and only decides where to measure, not how good the photo is.
   - **If no bird is found**: Looks around the autofocus points that locked on (Canon only). For other cameras, and for photos that were resized or cropped, it looks at the center of the frame. If there is only plain sky there, it looks further out. Within a burst, photos in which the bird was found are preferred.
   - **Sharpness**: Smooths the photo by two known amounts and compares how much edge detail survives each. The ratio gives the width of the blur in pixels, whatever the contrast of the subject. Detail that comes from noise is subtracted first, and the blurriest direction counts, so camera shake is caught.
   - **Sharp enough**: By default, blur is acceptable up to the circle of confusion used in depth of field tables (1/1500 of the diagonal), so it can't be seen when viewing the whole photo.
   - **Ties**: Photos within 0.2 pixels of the sharpest are equally sharp to within measurement error. The one with the fewest blown highlights on the bird wins.
   - *Note: For non-RAW fallback files (like HEIF/JPG), the direct image data is used instead of a RAW thumbnail extraction.*
5. **Rating**: Rates the best photo per burst by whether it is sharp, and the rest below it. Uses the bundled ExifTool Perl engine to call `exiftool -XMP:Rating=X` and overwrites the metadata in place.

### Limits

- It doesn't always find the bird, mostly when the bird is tiny, very dark or behind branches. The summary shows when that happened to the best photo of a burst.
- It measures everything in a box around the bird, so a sharp branch or splash right in front of the bird counts too.
- It looks for birds in the photo as stored, so it finds fewer of them in photos taken with the camera held vertically.
- It knows nothing about pose, eye contact or composition.

## Development

Requires Python 3.9+. We use `uv` for blazing fast dependency management.

```bash
python -m venv .venv
.venv\Scripts\activate  # Windows
# source .venv/bin/activate  # macOS/Linux
pip install -e .
pytest
```

## Building

To build the standalone single-file distribution, use PyInstaller.

If building on **Windows**, the PyInstaller script will automatically bundle the copy of ExifTool included in this repository. Run `download_exiftool.py` only to replace that copy. If building on **macOS/Linux**, PyInstaller will skip bundling ExifTool and correctly assume the end-user has installed it via their package manager.

```bash
uv pip install pyinstaller
pyinstaller good-birds.spec
```

The executable will be located in the `dist/` directory.

## License

MIT License. See `LICENSE`.

The bundled bird detection model, YOLOX-Tiny, is copyright Megvii Inc. and licensed under the Apache License 2.0. See `good_birds/yolox_LICENSE.txt`.
