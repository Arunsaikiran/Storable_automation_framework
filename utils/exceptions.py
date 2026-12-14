class NoNewDataError(Exception):
    """Raised when the incremental window has no new data to validate."""

class NoNewSyncError(Exception):
    """Raised when the Sync date from API and Sync date from Control table is the same"""

class FreshnessCheckError(Exception):
    """Raised when the difference between the max date from both target and source is greater than the threshold"""

class NoSyncDates(Exception):
    """Raised when the sync dates are not present in the master sheet"""

