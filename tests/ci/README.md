# UTF-8 encoding check

The local `check-utf8` hook uses `isutf8` from the open-source `moreutils`
package. GitLab CI installs it alongside Git before `pre-commit run --all-files`.
For local use, install `moreutils` with your system package manager (for example,
`apt-get install moreutils` on Debian/Ubuntu or `brew install moreutils` on macOS),
then run:

```sh
pre-commit run check-utf8 --all-files
```

The hook checks pre-commit's selected `*.py` files, excluding `.cache` and
`.venv` directory components at any depth. It deliberately uses the default
`file` type filter, rather than `text`, so malformed Python files classified as
binary still reach the validator. Other extensions remain outside this check.
`isutf8 --` separates options from filenames, including names starting with `-`.
The CI job still has `allow_failure: true`.

## Concrete alternatives researched for #75

Research on 2026-10-03 used the linked upstream and package documentation.
These are specific candidates, not claims that all available validators have
been surveyed. No external validator was downloaded or installed during tests.

| Candidate | Evidence and suitability |
| --- | --- |
| `moreutils` / `isutf8`, documented package version 0.70-1 | A dedicated UTF-8 validator with a multiple-file CLI. The [packaged manual](https://manpages.debian.org/unstable/moreutils/isutf8.1.en.html) documents status 0 for valid UTF-8 and nonzero for invalid input or errors; invalid filenames are reported. The [upstream project](https://joeyh.name/code/moreutils/) lists release 0.70. It needs a system package, but no Python dependency or custom validation wrapper. |
| `check-unicode` v0.6.0 | The [project's PyPI documentation](https://pypi.org/project/check-unicode/) describes a pre-commit hook which rejects non-ASCII Unicode characters and invisible characters. That adds a character policy beyond byte validity, including rejection of valid UTF-8, so it is unsuitable here. |
| `editorconfig-checker` | Its [upstream documentation](https://github.com/editorconfig-checker/editorconfig-checker#charset-setting) describes charset detection and distinguishes `utf-8` from `utf-8-bom`, alongside other formatting rules. It could enforce an EditorConfig policy, but is not needed once the dedicated CLI is available. No version-specific execution or equivalence claim is made. |
| `iconv -f UTF-8 -t UTF-8` | Local byte probes in the earlier assessment rejected malformed sequences. It is a converter: checking files independently and discarding converted output would need a wrapper. `isutf8` already provides the validation CLI and error aggregation. |

## Decision and scope

Replace `encoding_check.py` with `isutf8`. A dedicated existing package meets
the issue's request; recursive discovery of untracked files is not an issue
requirement. The system package version comes from the runner's distribution;
0.70-1 identifies the manual inspected, not a version pin in the CI job.

The previous hook appended filenames to `--exclude-dirs` with `nargs="*"`.
That could silently exclude an invalid `sample.py` by basename. Direct filename
arguments remove that interface fault. During a normal commit pre-commit checks
selected staged paths; `--all-files` checks tracked paths. Unselected/untracked
Python files are no longer scanned. Python-only coverage, cache exclusions and
the CI job's failure policy are retained. Expanding coverage to other text
files remains a separate policy decision.

## Verification and limits

`tests/unit/test_utf8_hook.py` exercises pre-commit's real configuration loader,
file classifier and system-language runner. Five tests failed against the old
hook and passed after replacement. A temporary `isutf8` stand-in records argv
and returns a controlled status. It proves filename handling (including spaces,
non-ASCII names and option-like names), error-status propagation, nested
exclusions, inclusion of binary-classified `.py` files and selected-file scope.
It does not validate UTF-8 bytes or measure the actual utility's performance.

The actual `isutf8` executable was unavailable locally, so its decoder, the
system package installation and a full GitLab/pre-commit run were not executed.
The validation semantics above are documented behavior, not local execution
results. Tests use temporary directories outside the repository and need only
the already required `pre-commit` package:

```sh
python -B -m unittest discover -s tests/unit -p test_utf8_hook.py
```
