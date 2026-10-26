"""Bounded public-web search for organization-level customer prospects."""

from .analytics import now_utc, utc_now
from .schemas import CopilotError


class ProspectSearch:
    def __init__(self, *, clock=utc_now):
        self.clock = clock
        self._searches = 0

    def search_customer_prospects(self, args):
        if self._searches >= 8:
            raise CopilotError('prospect_search_limit', 'Prospect search limit reached for this conversation.')
        self._searches += 1
        try:
            from ddgs import DDGS
        except ImportError:
            raise CopilotError('prospect_search_unavailable', 'Install the desktop requirements to enable public prospect search.') from None
        query = args['query'].strip()
        try:
            found = DDGS(timeout=8).text(query, region='wt-wt', safesearch='moderate', max_results=args['limit'])
        except Exception:
            raise CopilotError('prospect_search_failed', 'Public web search failed. Refine the query or try again later.') from None
        if not isinstance(found, list):
            raise CopilotError('prospect_search_invalid', 'The search provider returned an unsupported response.')
        results = []
        for item in found[:args['limit']]:
            if not isinstance(item, dict):
                continue
            title, url, snippet = item.get('title'), item.get('href'), item.get('body')
            if not all(isinstance(value, str) for value in (title, url, snippet)):
                continue
            if not url.startswith('https://') or len(title) > 240 or len(url) > 2048:
                continue
            results.append(dict(title=title[:240], url=url, summary=snippet[:800]))
        return dict(query=query, results=results, result_count=len(results), as_of=now_utc(self.clock).isoformat(),
            source='Public web search results; verify each organization and its relevance at the linked source.',
            notes=['Search businesses and organizations, not private individuals. Results are unverified leads, not confirmed customers.',
                   'The search query is sent to public search providers; include only the product/service and target market, not private client details.',
                   'No emails, phone numbers, social profiles, or personal data are scraped. No outreach is sent.'])
