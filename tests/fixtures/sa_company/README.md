# Financial Display Fixtures

These are synthetic annual and quarterly cash-flow examples, not company
filings or a live acquisition record. They preserve the display layout from
an offline parser regression, including column spacing, number formats,
missing values, and duplicate row positions. Dates and amounts are fictional.

Both views contain adjacent, identical `Common & Preferred Stock Dividends Paid`
detail/subtotal rows in `Cash Flow From Financing Activities`. The fixtures test
narrow canonicalization, original row provenance, and rejection of conflicts.
