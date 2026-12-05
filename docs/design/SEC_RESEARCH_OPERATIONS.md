# SEC Research Retirement

The App no longer displays or opens structured SEC citations. Old conversations
and their ordinary tool history remain readable and replayable. Nothing is removed
from existing messages, databases, or captured files. Statements and article summaries
from other financial providers are unaffected.

The former collection settings, scheduled filing source, filing HTTP endpoints and
operator commands are not available. There is no replacement background collection.

## Previously Created Bundles And Receipts

A bundle created by the retired CLI includes the whole market SQLite database
and inventoried SEC objects, but not independent profile or SA stores. Research
events containing the citation are in the profile store. Keep the originals;
do not treat a bundle as a complete installation backup.

A backup marker in an old schema receipt certifies the backup, not a reset or
uninstall. In an interrupted operation, `phase` describes the resource change
and `receipt_phase` the last durable audit record; they need not be the same.
A missing receipt or an incomplete destination is not evidence that nothing
changed. No automatic migration, cleanup or replay is performed.
