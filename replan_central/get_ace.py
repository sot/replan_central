#!/usr/bin/env python

import argparse
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import numpy as np
import tables
from astropy.io import ascii
from Chandra.Time import DateTime

URL = "ftp://ftp.swpc.noaa.gov/pub/lists/ace/ace_epam_5m.txt"


def get_options():
    parser = argparse.ArgumentParser(description="Get ACE data")
    parser.add_argument("--h5", default="ACE.h5", help="HDF5 file name")
    return parser.parse_args()


def main():
    args = get_options()

    last_err = None
    for _ in range(3):
        try:
            urlob = urllib.request.urlopen(URL)
            urldat = urlob.read().decode()
            break
        except Exception as err:
            last_err = err
            time.sleep(5)
    else:
        print("Warning: failed to open URL {}: {}".format(URL, last_err))
        sys.exit(0)

    colnames = (
        "year month dom  hhmm  mjd secs destat de1 de4 pstat p1 p3 p5 p6 p7 anis_idx"
    ).split()
    data_colnames = ("destat de1 de4 pstat p1 p3 p5 p6 p7").split()

    # Data lines start with the year; everything else (":Data_list:", ":Created:"
    # and "#" lines) is header. Counting header lines instead dropped the first row.
    data_lines = [line for line in urldat.splitlines() if line[:1].isdigit()]
    if not data_lines:
        print("Warning: malformed ACE data: no data lines in the feed")
        sys.exit(0)
    try:
        dat = ascii.read(data_lines, guess=False, format="no_header", names=colnames)
    except Exception as err:
        print(("Warning: malformed ACE data so table read failed: {}".format(err)))
        sys.exit(0)

    # Strip up to two rows at the end if any values are bad (i.e. negative)
    for _ in range(2):
        if len(dat) > 0 and any(dat[name][-1] < 0 for name in data_colnames):
            dat = dat[:-1]
    if len(dat) == 0:
        # Stop before opening ACE.h5, so an all-bad feed can't create an empty table
        print("Warning: no usable ACE data rows in the feed")
        sys.exit(0)

    mjd = dat["mjd"] + dat["secs"] / 86400.0

    secs = DateTime(mjd, format="mjd").secs

    descrs = dat.dtype.descr
    descrs.append(("time", "f8"))
    newdat = np.ndarray(len(dat), dtype=descrs)
    for colname in colnames:
        newdat[colname] = dat[colname]
    newdat["time"] = secs

    with tables.open_file(
        args.h5, mode="a", filters=tables.Filters(complevel=5, complib="zlib")
    ) as h5:
        if "/data" not in h5:
            h5.create_table(h5.root, "data", newdat, "ACE rates", expectedrows=2e7)
        else:
            table = h5.root.data
            if len(table) > 0:
                # Append only rows newer than the archive's last row
                newdat = newdat[newdat["time"] > table.col("time")[-1]]
            table.append(newdat)
        h5.root.data.flush()


if __name__ == "__main__":
    main()
