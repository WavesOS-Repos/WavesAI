#!/usr/bin/env python3
"""
WavesAI Search Engine Module
Handles Wikipedia and DuckDuckGo web searches
"""

import os
import requests
import re
from html import unescape
from typing import Optional
from bs4 import BeautifulSoup
from datetime import datetime
import xml.etree.ElementTree as ET
import time
import hashlib

class SearchEngine:
    """Handles all search operations for WavesAI"""
    
    def __init__(self):
        self.user_agent = 'WavesAI/1.0 (https://github.com/wavesai/wavesai)'
        self.browser_agent = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
        try:
            self.request_timeout = float(os.getenv('WAVESAI_SEARCH_TIMEOUT', '6'))
        except Exception:
            self.request_timeout = 6
        
        # Caching system (5 minute cache)
        self.cache = {}
        self.cache_duration = 300  # 5 minutes in seconds
    
    def search_wikipedia(self, query: str) -> str:
        """Search Wikipedia for comprehensive information"""
        try:
            # Wikipedia API search
            search_url = "https://en.wikipedia.org/api/rest_v1/page/summary/" + query.replace(' ', '_')
            
            headers = {'User-Agent': self.user_agent}
            response = requests.get(search_url, headers=headers, timeout=self.request_timeout)
            
            if response.status_code == 200:
                data = response.json()
                result_parts = []
                
                # Get title
                if data.get('title'):
                    result_parts.append(f"**{data['title']}**")
                
                # Get extract (summary)
                if data.get('extract'):
                    extract = data['extract']
                    result_parts.append(f"**Summary:**\n{extract}")
                
                # Get description
                if data.get('description'):
                    result_parts.append(f"**Description:** {data['description']}")
                
                # Get coordinates for places
                if data.get('coordinates'):
                    coords = data['coordinates']
                    result_parts.append(f"**Location:** {coords.get('lat', 'N/A')}°N, {coords.get('lon', 'N/A')}°E")
                
                if result_parts:
                    return "\n\n".join(result_parts)
            
            # If direct search fails, try search API
            search_api_url = "https://en.wikipedia.org/w/api.php"
            search_params = {
                'action': 'query',
                'format': 'json',
                'list': 'search',
                'srsearch': query,
                'srlimit': 3
            }
            
            search_response = requests.get(search_api_url, params=search_params, headers=headers, timeout=self.request_timeout)
            
            if search_response.status_code == 200:
                search_data = search_response.json()
                if search_data.get('query', {}).get('search'):
                    results = []
                    for result in search_data['query']['search'][:3]:
                        title = result.get('title', '')
                        snippet = result.get('snippet', '')
                        # Clean HTML tags from snippet
                        snippet = re.sub(r'<[^>]+>', '', snippet)
                        snippet = unescape(snippet)
                        
                        if title and snippet:
                            results.append(f"**{title}**\n{snippet}")
                    
                    if results:
                        return "**Wikipedia Search Results:**\n\n" + "\n\n".join(results)
            
            return "No Wikipedia articles found for that query."
            
        except Exception as e:
            return f"Wikipedia search failed: {str(e)}"
    
    def search_web(self, query: str) -> str:
        """Search the web for any query. Tries multiple strategies in order:
        1. DuckDuckGo Instant Answer API (best for factual/Wikipedia topics)
        2. DuckDuckGo HTML scraping (works for current events, people, prices)
        3. Google News RSS (fallback for news queries)
        """
        try:
            # ── Strategy 1: DuckDuckGo Instant Answer API ────────────────
            api_url = (f"https://api.duckduckgo.com/?q={requests.utils.quote(query)}"
                       f"&format=json&no_html=1&skip_disambig=1&t=wavesai")
            try:
                api_response = requests.get(api_url, timeout=self.request_timeout,
                                            headers={'User-Agent': self.user_agent})
                api_data = api_response.json()
                result_parts = []
                if api_data.get('AbstractText') and len(api_data['AbstractText']) > 80:
                    src = api_data.get('AbstractSource', 'Wikipedia')
                    result_parts.append(f"{api_data['AbstractText']}\n(Source: {src})")
                if api_data.get('Answer'):
                    result_parts.append(f"Answer: {api_data['Answer']}")
                if api_data.get('Definition'):
                    result_parts.append(f"Definition: {api_data['Definition']}")
                if result_parts:
                    return "\n\n".join(result_parts)
            except Exception:
                pass

            # ── Strategy 2: DuckDuckGo HTML scraping ─────────────────────
            try:
                search_url = f"https://html.duckduckgo.com/html/?q={requests.utils.quote(query)}"
                headers = {
                    'User-Agent': ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
                                   '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'),
                    'Accept-Language': 'en-US,en;q=0.9',
                    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                }
                resp = requests.get(search_url, headers=headers, timeout=10)
                if resp.status_code == 200:
                    soup = BeautifulSoup(resp.text, 'html.parser')
                    results = []
                    # DuckDuckGo HTML result structure
                    for result in soup.select('.result, .web-result')[:6]:
                        title_tag = result.select_one('.result__a, a.result__url')
                        snippet_tag = result.select_one('.result__snippet, .result__desc')
                        title = title_tag.get_text(strip=True) if title_tag else ''
                        snippet = snippet_tag.get_text(strip=True) if snippet_tag else ''
                        if title and len(title) > 3:
                            results.append(f"• {title}" + (f"\n  {snippet}" if snippet else ""))
                    if results:
                        return f"Search results for '{query}':\n\n" + "\n\n".join(results)
            except Exception:
                pass

            # ── Strategy 3: Google News RSS (for news/current-events queries) ─
            try:
                rss_url = (f"https://news.google.com/rss/search?"
                           f"q={requests.utils.quote(query)}&hl=en&gl=US&ceid=US:en")
                rss_resp = requests.get(rss_url, headers={'User-Agent': self.browser_agent},
                                        timeout=self.request_timeout)
                if rss_resp.status_code == 200:
                    root = ET.fromstring(rss_resp.content)
                    items = root.findall('.//item')[:5]
                    if items:
                        lines = []
                        for item in items:
                            t = item.find('title')
                            if t is not None and t.text:
                                clean = re.sub(r'\s*-\s*[^-]+$', '', t.text.strip())
                                lines.append(f"• {clean}")
                        if lines:
                            return f"Latest results for '{query}':\n" + "\n".join(lines)
            except Exception:
                pass

            return (f"I was unable to find current web results for '{query}', sir. "
                    f"You can search directly in your browser: EXECUTE_COMMAND:firefox &")

        except Exception as e:
            return f"Search error: {e}"
    
    def _get_cache_key(self, prefix: str, query: str) -> str:
        """Generate cache key"""
        return f"{prefix}:{hashlib.md5(query.encode()).hexdigest()}"
    
    def _get_cached(self, cache_key: str):
        """Get cached data if still valid"""
        if cache_key in self.cache:
            data, timestamp = self.cache[cache_key]
            if time.time() - timestamp < self.cache_duration:
                return data
        return None
    
    def _set_cache(self, cache_key: str, data):
        """Set cache data"""
        self.cache[cache_key] = (data, time.time())
    
    def _fetch_google_news_rss(self, query: str = "india", language: str = "en") -> list:
        """Fetch news from Google News RSS (Free, No API key, Unlimited)"""
        try:
            # Check cache first
            cache_key = self._get_cache_key("google_news", query)
            cached = self._get_cached(cache_key)
            if cached:
                return cached
            
            url = f"https://news.google.com/rss/search?q={query}&hl={language}&gl=IN&ceid=IN:en"
            response = requests.get(url, headers={'User-Agent': self.browser_agent}, timeout=self.request_timeout)
            
            root = ET.fromstring(response.content)
            articles = []
            
            for item in root.findall('.//item')[:10]:
                title = item.find('title').text if item.find('title') is not None else ''
                description = item.find('description').text if item.find('description') is not None else ''
                pub_date = item.find('pubDate').text if item.find('pubDate') is not None else ''
                
                # Clean HTML from description
                if description:
                    description = re.sub(r'<[^>]+>', '', description)
                    description = unescape(description)
                
                articles.append({
                    'title': title,
                    'description': description[:200] + "..." if len(description) > 200 else description,
                    'date': pub_date,
                    'source': 'Google News'
                })
            
            # Cache the results
            self._set_cache(cache_key, articles)
            return articles
        except:
            return []
    
    def _fetch_reddit_trending(self, subreddit: str = 'worldnews') -> list:
        """Fetch trending from Reddit (Free, No login, Unlimited)"""
        try:
            # Check cache first
            cache_key = self._get_cache_key("reddit", subreddit)
            cached = self._get_cached(cache_key)
            if cached:
                return cached
            
            url = f"https://www.reddit.com/r/{subreddit}/hot.json?limit=10"
            headers = {'User-Agent': self.browser_agent}
            response = requests.get(url, headers=headers, timeout=self.request_timeout)
            
            data = response.json()
            articles = []
            
            for post in data.get('data', {}).get('children', [])[:10]:
                post_data = post.get('data', {})
                title = post_data.get('title', '')
                selftext = post_data.get('selftext', '')
                score = post_data.get('score', 0)
                
                articles.append({
                    'title': title,
                    'description': selftext[:200] + "..." if len(selftext) > 200 else selftext,
                    'score': score,
                    'source': f'Reddit r/{subreddit}'
                })
            
            # Cache the results
            self._set_cache(cache_key, articles)
            return articles
        except:
            return []
    
    def _fetch_hackernews(self) -> list:
        """Fetch top stories from HackerNews (Free, No login, Unlimited)"""
        try:
            # Check cache first
            cache_key = self._get_cache_key("hackernews", "top")
            cached = self._get_cached(cache_key)
            if cached:
                return cached
            
            # Get top story IDs
            url = "https://hacker-news.firebaseio.com/v0/topstories.json"
            response = requests.get(url, timeout=self.request_timeout)
            story_ids = response.json()[:10]
            
            articles = []
            for story_id in story_ids:
                story_url = f"https://hacker-news.firebaseio.com/v0/item/{story_id}.json"
                story_response = requests.get(story_url, timeout=min(5, self.request_timeout))
                story = story_response.json()
                
                if story:
                    articles.append({
                        'title': story.get('title', ''),
                        'description': story.get('text', '')[:200] if story.get('text') else '',
                        'score': story.get('score', 0),
                        'source': 'HackerNews'
                    })
            
            # Cache the results
            self._set_cache(cache_key, articles)
            return articles
        except:
            return []
    
    def get_enhanced_news(self, query: str = "india", region: str = "india") -> str:
        """Get news from multiple free sources"""
        try:
            all_articles = []
            
            # Get from Google News RSS (best coverage)
            google_articles = self._fetch_google_news_rss(query)
            all_articles.extend(google_articles)
            
            # Get from Reddit for trending discussions
            if region.lower() in ["india", "indian"]:
                reddit_articles = self._fetch_reddit_trending('india')
            elif region.lower() in ["world", "global"]:
                reddit_articles = self._fetch_reddit_trending('worldnews')
            elif region.lower() in ["tech", "technology"]:
                reddit_articles = self._fetch_reddit_trending('technology')
                # Also get HackerNews for tech
                hn_articles = self._fetch_hackernews()
                all_articles.extend(hn_articles)
            else:
                reddit_articles = self._fetch_reddit_trending('worldnews')
            
            all_articles.extend(reddit_articles)
            
            # Format results - LIMIT to 7 articles to fit context window
            if all_articles:
                formatted = f"**Enhanced News** (as of {datetime.now().strftime('%B %d, %Y')})\n\n"
                
                # Only include top 7 articles to avoid context window overflow
                for i, article in enumerate(all_articles[:7], 1):
                    formatted += f"{i}. **{article['title']}**\n"
                    if article.get('description'):
                        # Limit description to 150 chars to save tokens
                        desc = article['description'][:150]
                        formatted += f"   {desc}...\n" if len(article['description']) > 150 else f"   {desc}\n"
                    if article.get('score'):
                        formatted += f"   Score: {article['score']} | "
                    formatted += f"*Source: {article['source']}*\n\n"
                
                return formatted
            else:
                return "Unable to fetch news at the moment."
        except Exception as e:
            return f"News fetch error: {str(e)}"

    def search_news(self, query: str = "latest news", region: str = "india") -> str:
        """Fetch real-time news from multiple FREE sources (Google News, Reddit, HackerNews, etc.)"""
        try:
            # Use enhanced news with multiple free sources
            enhanced_results = self.get_enhanced_news(query, region)
            
            if enhanced_results and "Unable to fetch" not in enhanced_results:
                return enhanced_results
            
            # Fallback to direct scraping if enhanced fails.
            # NOTE: this used to call self._fetch_ndtv_news() / _fetch_times_of_india_news() /
            # _fetch_bbc_news() / _fetch_reuters_news() — none of those methods exist anywhere
            # in this class, so India/world news silently produced "News fetch error:
            # 'SearchEngine' object has no attribute '_fetch_ndtv_news'" instead of real
            # results whenever get_enhanced_news() failed. Using the same search_web
            # fallback as every other region is simpler and actually works.
            return self.search_web(f"latest {region} news today")
                
        except Exception as e:
            return f"News fetch error: {str(e)}. Please visit news websites for latest updates."
