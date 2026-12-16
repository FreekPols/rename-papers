# Rename Papers

A local Python utility for organizing collections of scientific PDF files. Rename Papers extracts bibliographic information from PDFs, gives files consistent and descriptive names, and generates a BibTeX bibliography and a searchable Markdown overview of the collection.

Version 5 provides both a graphical user interface (GUI) and a command-line interface (CLI). It is designed for researchers, students, educators, and anyone managing a large collection of academic literature.

## Features

- Extracts titles, authors, publication years, abstracts, and keywords from PDF text and metadata.
- Generates consistent filenames using the first author's surname, publication year, and significant title words.
- Renames, copies, or moves PDFs, with optional recursive scanning of subfolders.
- Uses heuristics to identify scientific articles and skips likely non-scientific documents by default.
- Provides a preview of proposed filenames and warnings for uncertain metadata.
- Allows manual correction of authors, year, title, keywords, and filenames in the GUI.
- Generates a cumulative BibTeX bibliography and a Markdown table with clickable links to PDFs.
- Resolves filename collisions by appending numeric suffixes.
- Speeds up large scans through parallel processing and a local metadata cache.
- Logs file operations and supports undoing the last rename or move batch in the GUI.
- Runs entirely locally, without an API key, account, internet connection, or external AI service.

## Versions
|version|features|state|
|---|---|---|
|V5| incl markdown table & .bib file |tested|
|V4| renaming|tested|



## Installation

### Recommended: Pixi

The repository includes a `pixi.toml` manifest for managing the Python environment and running the application. This is the recommended setup for Windows users.

1. Install [Pixi](https://pixi.sh/) if it is not already installed.
2. Clone this repository and open a terminal in its root directory (where `pixi.toml` is located).
3. Install the project environment:

```bash
pixi install
```

The manifest specifies the following environment:

| Setting | Value |
| --- | --- |
| Workspace | `rename-papers` |
| Workspace version | `0.1.0` |
| Platform | `win-64` (64-bit Windows) |
| Package channel | `conda-forge` |
| Python | `3.14.*` |
| `pdfminer.six` | `>=20260107,<20260108` |

Pixi installs the specified dependencies in a dedicated project environment; a separate Python or pip installation is not required for this setup. Internet access may be required to install the environment initially, but the application itself processes PDFs locally.

The manifest defines two tasks:

| Command | Action |
| --- | --- |
| `pixi run v5` | Launch Version 5 (current version). |
| `pixi run v4` | Launch Version 4 (legacy version). |

The tasks use the corresponding Python scripts in the repository. This README describes Version 5.

> **Platform note:** The supplied Pixi manifest currently targets Windows only. For macOS or Linux, use the manual installation below, or extend the manifest with the appropriate platform and verify that the dependencies are available.
### Manual installation
#### Requirements

- Python 3 (Python 3.10 or newer recommended).
- `pdfminer.six` for PDF text and layout extraction.
- Tkinter, included with most desktop Python installations, for the graphical interface.

The application consists of a single Python script, `rename_papers_V5.py`. It is intended for use on Windows, macOS, and Linux; the CLI can also be used without a graphical desktop.

Download the script or clone this repository, then open a terminal in the directory containing the script and install the dependency:

```bash
python -m pip install pdfminer.six
```

If your system uses `python3` instead of `python`, substitute that command throughout this guide. On Linux, you may need to install your distribution's Tkinter package separately if you want to use the GUI (for example, `python3-tk` on Debian-based distributions).

## Getting started

### Graphical interface

Launch the application without any arguments:

```bash
python rename_papers_V5.py
```

1. Click **Browse...** to select the folder containing your PDFs.
2. Enable **Include subfolders** if your collection is organized in nested directories.
3. Choose an operation:
   - **Rename in place:** change filenames in their original folders.
   - **Rename + copy to folder:** create renamed copies in a separate folder, leaving originals intact. This is the default and recommended for a first run.
   - **Rename + move (cut) to folder:** move the original files into a separate folder with their new names.
4. Select an output folder if you are copying or moving files.
5. Configure the filename format and click **Scan PDFs**.
6. Review the current and proposed filenames. Select a PDF to correct its authors, year, title, keywords, or proposed filename, or to exclude it from the operation.
7. Review any warnings and open the original PDF when needed.
8. Click the rename, copy, or move button and confirm the operation.

The program creates or updates the bibliography and Markdown overview automatically when the selected files are processed.

### Command-line interface

Supply a folder path to use the CLI instead of the GUI. A scan is a dry run unless you explicitly add `--apply`. A dry run may update the local metadata cache, but it does not rename, copy, or move the PDFs or generate the bibliography and Markdown files.

**Preview proposed changes:**

```bash
python rename_papers_V5.py "./papers" --recursive
```

**Copy renamed PDFs to a separate folder:**

```bash
python rename_papers_V5.py "./papers" --recursive --copy-to "./organized" --apply
```

To preview this operation first, run the same command without `--apply`.

**Rename PDFs in their original folders:**

```bash
python rename_papers_V5.py "./papers" --apply
```

**Move renamed PDFs to another folder:**

```bash
python rename_papers_V5.py "./papers" --recursive --move-to "./organized" --apply
```

**Customize filenames:**

```bash
python rename_papers_V5.py "./papers" --pattern "{year}_{author}_{title}" --words 5 --join "-" --etal
```

**Show all available options:**

```bash
python rename_papers_V5.py --help
```

### CLI reference

| Option | Description |
| --- | --- |
| `folder` | Input folder containing PDFs. Omit it to launch the GUI. |
| `-r`, `--recursive` | Include subfolders. |
| `--copy-to OUTFOLDER` | Copy renamed PDFs to the specified folder. |
| `--move-to OUTFOLDER` | Move renamed PDFs to the specified folder. |
| `--apply` | Perform the planned operation. Without it, only preview the changes. |
| `--pattern PATTERN` | Filename template. Default: `{author}_{year}_{title}`. |
| `--words N` | Number of significant title words to keep. Default: 4. |
| `--join {_, -, space, none}` | Separator between title words. Default: underscore. |
| `--keep-accents` | Preserve accented characters in generated filenames. |
| `--etal` | Append `_etal` to the author component when multiple authors are detected. |
| `--max-length N` | Maximum length of the generated filename stem. Default: 100. |
| `--include-all` | Include PDFs that do not appear to be scientific papers. |
| `--no-cache` | Disable use and updating of the metadata cache for this run. |
| `-h`, `--help` | Display command-line help. |

The copy and move options are mutually exclusive. If neither is specified, the program renames files in place. Copy and move operations collect files into the selected output folder rather than reproducing the source folder hierarchy.

## Filename format

By default, PDFs are renamed according to the following template:

```text
{author}_{year}_{title}.pdf
```

For example, an article titled *Teaching Quantum Physics in Secondary Education* by John Smith, published in 2024, becomes:

```text
Smith_2024_Teaching_Quantum_Physics_Secondary.pdf
```

| Placeholder | Meaning |
| --- | --- |
| `{author}` | Surname of the first author. |
| `{year}` | Detected publication year. |
| `{title}` | The selected number of significant title words. |

Common English stop words, such as *the*, *of*, and *in*, are omitted when generating the title component. Accents are converted to plain ASCII by default. This changes filenames only, not the bibliographic metadata.

Example variations:

| Configuration | Example filename |
| --- | --- |
| Default | `Smith_2024_Teaching_Quantum_Physics_Secondary.pdf` |
| Year first | `2024_Smith_Teaching_Quantum_Physics_Secondary.pdf` |
| Multiple authors with `--etal` | `Smith_etal_2024_Teaching_Quantum_Physics_Secondary.pdf` |
| Hyphen-separated title words | `Smith_2024_Teaching-Quantum-Physics-Secondary.pdf` |

If an author or year cannot be detected, the filename uses `Unknown` or `nd`, respectively. Conflicting filenames receive a numeric suffix such as `_2` or `_3`. This prevents ordinary naming collisions; it does not identify duplicate articles by DOI or remove duplicate PDFs.

## Generated files

The following example shows the contents of an output folder after processing a batch:

```text
organized/
├── Smith_2024_Teaching_Quantum_Physics_Secondary.pdf
├── Jones_2023_Conceptual_Understanding_Physics.pdf
├── papers.bib
├── papers.md
├── rename_log.csv
└── .rename_papers_index.json
```

For in-place operations, the catalog and log are written to the selected source root, including when PDFs are processed in subfolders.

### BibTeX bibliography — `papers.bib`

A UTF-8 BibTeX file containing one entry per indexed PDF, with a unique citation key, author(s), full detected title, year, keywords, and file path where available.

Example:

```bibtex
@misc{Smith_2024_Teaching_Quantum_Physics_Secondary,
  author = {John Smith and Anna Jones},
  title = {{Teaching Quantum Physics in Secondary Education}},
  year = {2024},
  keywords = {quantum physics, science education},
  file = {Smith_2024_Teaching_Quantum_Physics_Secondary.pdf}
}
```

Entries use `@misc` because journal names, volume numbers, issues, and page ranges are not systematically extracted. Review and enrich the bibliography before using it as a publication-ready reference list.

### Markdown overview — `papers.md`

An alphabetically sorted table of indexed PDFs containing all detected authors, full titles, links to the files, and keywords.

| Author(s) | Title | File | Keywords |
| --- | --- | --- | --- |
| Anna Jones | Conceptual Understanding in Physics | [PDF](Jones_2023_Conceptual_Understanding_Physics.pdf) | physics education; conceptual learning |
| John Smith; Anna Jones | Teaching Quantum Physics in Secondary Education | [PDF](Smith_2024_Teaching_Quantum_Physics_Secondary.pdf) | quantum physics; science education |

Links are normally relative to the location of the Markdown file. Keep the Markdown file and PDFs together in their original relative folder structure. Some Markdown viewers may restrict access to local files.

### Persistent index — `.rename_papers_index.json`

The program maintains a local JSON index as the source for both generated exports. Subsequent batches add records or update existing records for the same file path. In in-place mode, selected PDFs whose names already match the proposed names are also indexed.

Keep this file with the catalog. Do not edit the generated BibTeX or Markdown files directly if you intend to run the program again: they are regenerated from the index. Make metadata corrections in the application before processing, or keep a separate copy of the bibliography for manual enrichment.

Existing unrelated files named `papers.bib` or `papers.md` are protected against automatic overwriting. If such files are present, choose another output folder or rename them before proceeding.

### Operation log — `rename_log.csv`

Records the timestamp, operation type, original path, and destination path for successful rename, copy, and move operations.

## How metadata extraction works

Rename Papers analyzes PDF metadata and the spatial layout of text using `pdfminer.six`. It uses font size, text position, headings, and other heuristics to identify bibliographic information. It typically reads the first article page and reads a second page when additional information is needed. It also attempts to recognize and skip repository cover sheets.

Keywords are taken from explicit keyword sections (such as *Keywords* or *Index Terms*) or PDF metadata. Missing keywords are left blank rather than inferred or generated.

For large batches, the program can analyze PDFs in parallel. The extracted information is cached in:

```text
~/.pdf_paper_tools_cache.json
```

The cache is keyed by a fingerprint of file content and can speed up scans even after PDFs are renamed. Delete the cache file while the program is closed if you want to force a fresh extraction, or use `--no-cache` in the CLI.

## Safety and privacy

- Start with copy mode when processing an important collection. Keep a backup before using rename or move mode.
- Always preview the proposed names and review uncertain metadata.
- CLI operations require the explicit `--apply` flag before modifying PDFs.
- The GUI's **Undo last change** button restores the previous names and locations after the most recent rename or move batch in the current session and updates the catalog. It does not undo copies or provide persistent undo after closing the program or starting a new scan.
- Extraction is entirely local. No PDF text, metadata, or files are transmitted by the script.
- The local cache stores extracted titles, authors, years, abstracts, keywords, and related scan information. The generated index and exports also contain bibliographic metadata.

## Known limitations

- Scanned, image-only, and some poorly encoded PDFs require external OCR before their text can be recognized reliably.
- Metadata extraction and scientific-paper detection are heuristic; unusual layouts, incomplete author lists, and inconsistent publication dates may produce incorrect results.
- Keyword extraction requires recognizable keyword headings or embedded metadata.
- The program does not query Crossref, DOI registries, or other online bibliographic databases.
- BibTeX references are intentionally incomplete and should be checked before citing.
- The catalog tracks paths within a processing location. If files are renamed, moved, or deleted outside the application, the existing catalog is not automatically reconciled. Catalogs in different output folders are not synchronized.
- Multiple copies of the same article can be cataloged as separate PDF files.
- If the output cannot be written after a PDF operation, the application reports the error; the file changes may already have occurred. Review the operation log and index before retrying.

## Troubleshooting

| Problem | Suggested action |
| --- | --- |
| The program reports that `pdfminer.six` is missing. | Run `python -m pip install pdfminer.six` using the same Python interpreter. |
| The GUI does not open. | Verify that Tkinter is installed, or run the program with a folder argument to use the CLI. |
| A PDF is skipped. | Review the warning; enable inclusion of all PDFs if the file is a scientific article. |
| The proposed filename is incorrect. | Correct the extracted authors, year, or title, or edit the filename directly in the GUI. |
| Keywords are missing. | Open the PDF and enter its keywords manually in the GUI. |
| The bibliography cannot be updated. | Check write permissions, naming conflicts, and that the persistent index has not been deleted. |
| A Markdown link is broken. | Check that the PDF is still in the corresponding relative location and that your Markdown viewer permits local links. |

