# PR #6758: Add alternative names to affiliations (#6758)
Merged 2025-03-17; Python app lines changed: 285; app lines: 293

## PR description
WIP
Adds a column to Affiliation for alternative names, which can be used for searching in `RHSearchAffiliations`.
Also does some improvements to the search query.

## Screening notes
Need: Users searching predefined affiliations should find them by alternative names (acronyms, translations), with better, accent-insensitive search ranking.
Interface a test would need: ['Affiliation.alt_names', '/user/search/affiliations?q=...']
