<!--
Email text to send to users with <session>_outputs.zip from visit_check.py.
Copy everything below the line into the email.

Keep this in step with visit_check.py: if you change what goes into the zip
or the layout of the HTML report, update this text in the same change.
-->

---

**Your samples**

The default procedure for samples after a mail-in session to I15-1 is disposal. If you would like to arrange for your samples to be returned to you, please get in contact with the team. If we don't hear from you in the next 4 weeks, your samples will be disposed of.

\
**Allocated shifts**

The "sample-based" session type we used for this session has a wide date range: we now calculate how much time your session actually used and add this to the UAS. You will see a suggested time in the report which is checked before being added to the UAS.

\
**Your session data**

The attached zip file holds the reduced data and a summary report for your instrument session. When you unzip it you'll find an `outputs` folder containing:

- **`<session>_report.html`**: a summary report of the session. Open it in any web browser; it needs no internet connection or extra software. It shows:
  - how many data collections were processed, the samples measured and an estimate of the beamtime used
  - a **Samples** table: for each sample, the scans collected, how many were processed, and a preview of its diffraction pattern
  - an **All scans** table with each scan's sample, scan type, timings and processing status. You can sort the table and choose which columns to show.
  - a collapsed **Processing diagnostics** section at the end with technical details for any scans that need attention. Notes there about warnings do not mean the data is unusable.

- **`<session>_summary.csv`**: the per-scan information as a spreadsheet, for Excel or for your own analysis scripts.

- **`q/`**: one reduced 1D diffraction pattern per scan as intensity versus Q, named `i15-1-<scan number>_q.xy`.

- **`tth/`**: the same patterns as intensity versus 2θ, named `i15-1-<scan number>_tth.xy`.

The `.xy` files are plain two-column text files that most analysis programs can read directly. Lines starting with `#` are header comments. Patterns are only included for scans that processed successfully. Any scan without a pattern is listed in the report's Processing diagnostics section with the reason.

\
Centring and alignment scans are left out of the report and the data folders.

\
The full raw and processed data remain available in your visit directory at Diamond, which can be accessed using the normal routes as detailed at https://www.diamond.ac.uk/Users/Experiment-at-Diamond/IT-User-Guide/Not-at-DLS/Retrieve-data.html. 

\
If you have any questions about the data or anything in the report, please get in touch.
