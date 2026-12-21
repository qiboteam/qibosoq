# Qibosoq

[![codecov](https://codecov.io/gh/qiboteam/qibosoq/branch/main/graph/badge.svg?token=1EKZKVEVX0)](https://codecov.io/gh/qiboteam/qibosoq)
![PyPI - Version](https://img.shields.io/pypi/v/qibosoq)
![PyPI - Python Version](https://img.shields.io/pypi/pyversions/qibosoq)

Repository for developing server side of RFSoC fpga boards Qibosoq is a server
for integrating [Qick](https://github.com/openquantumhardware/qick) in the
[Qibolab](https://github.com/qiboteam/qibolab) ecosystem for executing arbitrary
pulses sequences on QPUs.

## Documentation

[![docs](https://github.com/qiboteam/qibosoq/actions/workflows/publish.yml/badge.svg)](https://qibo.science/qibosoq/stable/)

The complete documentation can be found at:

- [qibo.science/qibosoq/stable](https://qibo.science/qibosoq/stable/)
- [qibo.science/qibosoq/latest](https://qibo.science/qibosoq/latest/)

## Installation

Please refer to the
[documentation](https://qibo.science/qibosoq/stable/getting-started/installation.html)
for installation instructions.

## Configuration parameters

In `configuration.py` some default qibosoq parameters are hardcoded. They can be
changed using environment variables
([see documentation](https://qibo.science/qibosoq/stable/getting-started/usage.html)).

- IP of the server
- Port of the server
- Paths of log files
- Name of python loggers
- Path of bitstream
- Use of an external reference clock

The generators and readouts of each channel (e.g. multiplexed or not) are
detected from the loaded bitstream. By default the server loads the firmware of
its board (ZCU216 or RFSoC4x2) from the `firmwares` folder.

## Supported firmware

Qibosoq runs on QICK firmware with a tProc v2 (`qick_processor`). Firmware with
a tProc v1 is supported only by Qibosoq 0.1. The supported generators, readouts
and buffers are listed in the
[documentation](https://qibo.science/qibosoq/stable/getting-started/installation.html#supported-firmware).

## Run the server

The simplest way of executing the server is:

```
sudo -E python -m qibosoq
```

and the server can be closed with `Ctrl-C`.\
Note that with this command the script will close as soon as the terminal where
it's running is closed. To run the server in detached mode you can use:

```
nohup sudo -E python -m qibosoq &
```

And the server can be closed with `sudo kill <PID>` (PID will be saved in log).

## Supported QICK version

QICK is an evolving project, and as such, Qibosoq frequently adapts to its
changes to ensure ongoing support. The table below provides a brief overview of
the supported QICK versions corresponding to specific Qibosoq releases.

| Qibosoq version  | Supported QICK version  |
| ---------------- | ----------------------- |
| 0.1.0            | 0.2.135                 |
| 0.1.1            | >=0.2.165, <=0.2.181    |
| >=0.1.2, <=0.1.4 | >=0.2.211, <=0.2.249    |
| 0.1.5            | 0.2.291                 |
| 0.1.6            | >=0.2.421               |
| 0.2.0            | 0.2.421 (tProc v2 only) |

### TII boards

With TII boards the server can also be executed using the alias
`server-run-bkg`.

Also, two additional command are added in `.bashrc`: `serverinfo` and
`serverclose`. `serverinfo` will print the PID if the server is running,
otherwise will print "No running server". `serverclose` will close the server,
if it is running.

All these commands require sudo privileges.

## Contributing

Contributions, issues and feature requests are welcome! Feel free to check
<a href="https://github.com/qiboteam/qibosoq/issues"><img alt="GitHub issues" src="https://img.shields.io/github/issues-closed/qiboteam/qibosoq"/></a>

## Citation policy

[![arXiv](https://img.shields.io/badge/arXiv-2310.05851-b31b1b.svg)](https://arxiv.org/abs/2310.05851)
[![DOI](https://zenodo.org/badge/567203263.svg)](https://zenodo.org/badge/latestdoi/567203263)

If you use the package please refer to
[the documentation](https://qibo.science/qibo/stable/appendix/citing-qibo.html#publications)
for citation instructions
