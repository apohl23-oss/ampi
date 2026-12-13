"""Which commit this copy of AMPI was built from, so the update check can compare it with GitHub.

`git archive` fills in the placeholders (see .gitattributes, export-subst), and so do GitHub's source downloads.
The release workflow and the Dockerfile fill them in with packaging/stamp_build.py. In a plain git checkout they stay
as they are; AMPI then asks git.
"""

COMMIT = "$Format:%H$"
COMMIT_DATE = "$Format:%cI$"
