import argparse
import sys
import logging
from pathlib import Path
from typing import Optional

import click
import rawpy
from PIL import Image
from rich.console import Console
from rich.progress import Progress
from rich.table import Table

from good_birds.burst import group_into_bursts
from good_birds.models import ScoredPhoto
from good_birds.rating import is_exiftool_installed, read_existing_ratings, write_rating
from good_birds.scanner import scan_directory
from good_birds.scorer import pick_best, score_photo, sharp_limit

console = Console()

def measure_photo(photo: ScoredPhoto, img: Image.Image, max_blur: Optional[float]) -> None:
    """Measure a photo and record the results on it."""
    score = score_photo(photo.info, img)
    limit = sharp_limit(*img.size) if max_blur is None else max_blur
    photo.blur = score.blur
    photo.clipping = score.clipping
    photo.on_bird = score.on_bird
    photo.sharp = score.blur is not None and score.blur <= limit
    photo.scored = True


@click.command()
@click.argument('directory', type=click.Path(exists=True, file_okay=False, dir_okay=True, path_type=Path))
@click.option('--burst-threshold', default=1.0, help='Seconds between shots to group as burst')
@click.option('--max-blur', type=float, default=None, help='Most blur in pixels for a photo to count as sharp. Default: 1/6000 of the diagonal, too small to see when viewing the whole photo.')
@click.option('--rating-best', default=5, help='Star rating for best photo')
@click.option('--rating-soft', default=3, help='Star rating for best photo if it is not sharp')
@click.option('--rating-rest', default=1, help='Star rating for non-best photos')
@click.option('--dry-run', is_flag=True, help='Show results without writing ratings')
@click.option('--verbose', is_flag=True, help='Show detailed scoring info')
@click.option('--log', is_flag=True, help='Enable writing debug logs to good_birds.log in the target directory')
@click.option('--exclude-non-raw', is_flag=True, help='Only scan and score RAW files, skipping JPG, HEIF, WEBP.')
@click.option('--sidecar/--no-sidecar', default=True, help='Write XMP sidecar files (.xmp) for Darktable/RawTherapee/RapidRaw compatibility (default: enabled).')
@click.option('--rr-sidecar/--no-rr-sidecar', default=False, help='Write RapidRaw sidecar files (.rrdata) for native RapidRaw compatibility (default: disabled).')
@click.option('--write-exif/--no-write-exif', default=True, help='Write EXIF data to image (default: enabled).')
@click.option('--overwrite-ratings', is_flag=True, help='Replace ratings that photos already have. By default, rated photos are left alone.')
def main(
    directory: Path,
    burst_threshold: float,
    max_blur: Optional[float],
    rating_best: int,
    rating_soft: int,
    rating_rest: int,
    dry_run: bool,
    verbose: bool,
    log: bool,
    exclude_non_raw: bool,
    sidecar: bool,
    rr_sidecar: bool,
    write_exif: bool,
    overwrite_ratings: bool
):
    """Good Birds - Sort and rate bird photography RAW bursts."""
    
    # Configure logging to go to a file in the target directory
    handlers = []
    if log:
        log_file = directory / "good_birds.log"
        handlers.append(logging.FileHandler(log_file, mode='w', encoding='utf-8'))
        
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        handlers=handlers
    )
    logger = logging.getLogger(__name__)
    logger.info(f"--- Starting good-birds CLI ---")
    logger.info(f"Target directory: {directory}")
    logger.info(f"Arguments: burst_threshold={burst_threshold}, max_blur={max_blur}, dry_run={dry_run}")
    
    if not write_exif and not sidecar and not rr_sidecar:
        logger.error("write_exif, sidecar, and rr_sidecar are all False -- no rating data would have been written.")
        console.print("Please set at least one of the following command line arguments: --write-exif, --sidecar, --rr-sidecar")
        sys.exit(1)

    if not dry_run and not is_exiftool_installed():
        logger.error("exiftool is not installed or not in PATH.")
        console.print("[bold red]Error:[/] exiftool is not installed or not in PATH.")
        console.print("Please install exiftool to write ratings, or use --dry-run.")
        sys.exit(1)
        
    console.print(f"[bold cyan]Scanning directory:[/] {directory}")
    
    # 1. Scan directory
    with console.status("[bold green]Scanning for RAW & image files..."):
        photos = scan_directory(directory, exclude_non_raw=exclude_non_raw)
        
    if not photos:
        console.print("[yellow]No supported RAW files found in directory.[/]")
        return
        
    console.print(f"Found [bold]{len(photos)}[/] RAW files.")
    
    # 2. Group into bursts
    bursts = group_into_bursts(photos, threshold_seconds=burst_threshold)
    
    # Filter out single-photo bursts if desired, but for now we'll process all
    # Just to apply the rating.
    
    console.print(f"Grouped into [bold]{len(bursts)}[/] bursts.")
    
    # 3. Score photos
    total_photos_to_score = sum(len(b) for b in bursts)
    
    with Progress(console=console) as progress:
        score_task = progress.add_task("[green]Scoring photos...", total=total_photos_to_score)
        
        for burst in bursts:
            for p in burst.photos:
                try:
                    ext = p.info.path.suffix.lower()
                    if ext in ('.cr2', '.cr3', '.nef', '.arw', '.raw', '.orf'):
                        with rawpy.imread(str(p.info.path)) as raw:
                            thumb = raw.extract_thumb()
                            if thumb.format == rawpy.ThumbFormat.JPEG:
                                import io
                                measure_photo(p, Image.open(io.BytesIO(thumb.data)), max_blur)
                            else:
                                logger.error(f"No JPEG preview in {p.info.path.name}")
                    else:
                        # Non-raw file, open directly via PIL (handles JPG, WEBP, HEIF)
                        with Image.open(str(p.info.path)) as img:
                            measure_photo(p, img, max_blur)
                except Exception as e:
                    logger.error(f"Failed to score {p.info.path.name}: {e}", exc_info=True)
                    if verbose:
                        console.print(f"[yellow]Failed to score {p.info.path.name}: {e}[/]")
                        
                progress.advance(score_task)
                
            burst.best_photo = pick_best(burst.photos)

    # 4. Write ratings and show summary
    table = Table(title="Burst Summary")
    table.add_column("Burst", justify="right", style="cyan", no_wrap=True)
    table.add_column("Count", justify="right", style="magenta")
    table.add_column("Best Photo", style="green")
    table.add_column("Blur (px)", justify="right")
    table.add_column("Sharp")
    table.add_column("Bird")
    if verbose:
        table.add_column("Clipped", justify="right")

    # Without exiftool (only possible in a dry run), existing ratings are unknown
    protect_ratings = not overwrite_ratings and is_exiftool_installed()
    existing_ratings = {}
    if protect_ratings:
        existing_ratings = read_existing_ratings([p.info.path for b in bursts for p in b.photos if p.scored])

    unreadable = unmeasurable = already_rated = rating_unknown = failed = soft_bursts = birdless_bursts = 0

    with Progress(console=console) as progress:
        write_task = progress.add_task("[blue]Writing ratings...", total=total_photos_to_score)
        
        for i, burst in enumerate(bursts, 1):
            best = burst.best_photo
            
            if best:
                row = [f"#{i}", str(len(burst)), best.info.path.name, f"{max(best.blur, 0):.2f}", "yes" if best.sharp else "no", "found" if best.on_bird else "not found"]
                if verbose:
                    row.append(f"{best.clipping:.0%}")
                table.add_row(*row)
                if not best.sharp:
                    soft_bursts += 1
                if not best.on_bird:
                    birdless_bursts += 1
            
            for p in burst.photos:
                progress.advance(write_task)
                if not p.scored:
                    unreadable += 1
                    continue
                if p.blur is None:
                    logger.info(f"No detail to measure in {p.info.path.name}")
                    unmeasurable += 1
                    continue
                logger.info(f"{p.info.path.name}: blur {p.blur:.2f}px on the {'bird' if p.on_bird else 'focus point'}, clipped {p.clipping:.0%}")
                if protect_ratings:
                    if p.info.path not in existing_ratings:
                        rating_unknown += 1
                        continue
                    if existing_ratings[p.info.path] is not None:
                        logger.info(f"Keeping existing rating {existing_ratings[p.info.path]} on {p.info.path.name}")
                        already_rated += 1
                        continue

                if p is not best:
                    rating = rating_rest
                else:
                    rating = rating_best if p.sharp else rating_soft
                success = write_rating(p.info.path, rating, dry_run=dry_run, sidecar=sidecar, rr_sidecar=rr_sidecar, write_exif=write_exif)
                if not success:
                    failed += 1
                    logger.error(f"Failed to write rating to {p.info.path.name}")
                    if verbose:
                        console.print(f"[red]Failed to write to {p.info.path.name}[/]")

    logger.info("Scoring and rating completed.")

    console.print(table)

    if soft_bursts:
        console.print(f"In {soft_bursts} bursts, even the best photo is not sharp.")
    if birdless_bursts:
        console.print(f"In {birdless_bursts} bursts, no bird was found in the best photo, so sharpness was measured where the camera focused.")
    if unmeasurable:
        console.print(f"[yellow]Did not rate {unmeasurable} photos with no detail to measure.[/]")
    if already_rated:
        console.print(f"[yellow]Left {already_rated} already-rated photos alone. Use --overwrite-ratings to replace their ratings.[/]")
    if unreadable:
        console.print(f"[yellow]Did not rate {unreadable} photos that could not be read.[/]")
    if rating_unknown:
        console.print(f"[yellow]Did not rate {rating_unknown} photos whose existing rating could not be checked.[/]")
    
    if dry_run:
        console.print("[yellow]Dry run completed. No files were modified.[/]")
    elif failed:
        console.print(f"[bold red]Failed to write ratings to {failed} photos.[/]")
        sys.exit(1)
    else:
        console.print("[green]Processing completed successfully![/]")

if __name__ == "__main__":
    main()
