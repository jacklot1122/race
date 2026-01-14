#!/usr/bin/env python3
"""
Horse Racing Form Analyzer for Punters.com.au
Scrapes Australian horse racing form data and analyzes to find best winning chances.
Now includes multi-bookmaker odds comparison and market analysis.

Requirements:
    pip install requests beautifulsoup4 lxml selenium webdriver-manager
"""

import requests
from bs4 import BeautifulSoup
from datetime import datetime, date
import json
import re
from dataclasses import dataclass, field
from typing import Optional, Dict, List
import time
import statistics
from concurrent.futures import ThreadPoolExecutor, as_completed

# Selenium imports for bookmaker scraping
try:
    from selenium import webdriver
    from selenium.webdriver.chrome.service import Service
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    from webdriver_manager.chrome import ChromeDriverManager
    SELENIUM_AVAILABLE = True
except ImportError:
    SELENIUM_AVAILABLE = False


@dataclass
class BookmakerOdds:
    """Odds from a specific bookmaker."""
    bookmaker: str
    win_odds: float
    place_odds: float = 0.0
    timestamp: str = ""


@dataclass
class MarketAnalysis:
    """Market analysis for a horse across multiple bookmakers."""
    best_win_odds: float = 0.0
    best_win_bookmaker: str = ""
    best_place_odds: float = 0.0
    best_place_bookmaker: str = ""
    average_odds: float = 0.0
    odds_range: float = 0.0  # Difference between best and worst odds
    implied_probability: float = 0.0  # Based on average odds
    market_percentage: float = 0.0  # Overround for this horse
    is_favourite: bool = False
    is_value_bet: bool = False  # True if odds seem better than expected
    market_movement: str = ""  # "shortening", "drifting", "stable"
    bookmaker_consensus: str = ""  # "strong", "moderate", "weak"
    standout_score: float = 0.0  # How much this horse stands out in the race (0-100)
    is_best_bet: bool = False  # True only for truly standout picks
    race_rank: int = 0  # Position in race by score (1 = top pick)
    gap_to_second: float = 0.0  # Score gap to second place horse


@dataclass
class Horse:
    """Represents a horse in a race with form data."""
    number: int
    name: str
    barrier: int
    weight: float
    jockey: str
    trainer: str
    career_starts: int
    career_wins: int
    career_places: int
    last_5_runs: str  # Form string like "1x234"
    win_percentage: float
    place_percentage: float
    odds: float
    days_since_last_run: Optional[int]
    track_wins: int
    distance_wins: int
    score: float = 0.0  # Calculated winning chance score
    bookmaker_odds: List[BookmakerOdds] = field(default_factory=list)
    market_analysis: Optional[MarketAnalysis] = None


@dataclass
class Race:
    """Represents a race meeting."""
    track: str
    state: str
    race_number: int
    race_name: str
    distance: int
    race_time: str
    track_condition: str
    prize_money: str
    race_class: str
    horses: list
    market_overround: float = 0.0  # Total market percentage


class BookmakerOddsScraper:
    """
    Scrapes odds from Punters.com.au Compare Odds feature.
    This provides odds from multiple Australian bookmakers in one place.
    """
    
    # Bookmaker columns in order they appear on Punters Compare Odds
    # The order is: Punters (index), Best (skip), then actual bookmakers
    BOOKMAKER_ORDER = [
        'Punters', 'TAB', 'Sportsbet', 'Ladbrokes', 'Neds', 
        'PointsBet', 'Unibet', 'BlueBet', 'Betr', 'bet365', 'Betfair'
    ]
    
    def __init__(self, headless: bool = True):
        """
        Initialize the bookmaker odds scraper.
        
        Args:
            headless: Whether to run browser in headless mode (no visible window)
        """
        self.headless = headless
        self.driver = None
        self.odds_cache = {}
        
    def _init_driver(self):
        """Initialize the Selenium WebDriver."""
        if not SELENIUM_AVAILABLE:
            print("⚠️  Selenium not available. Install with: pip install selenium webdriver-manager")
            return False
            
        try:
            chrome_options = Options()
            if self.headless:
                chrome_options.add_argument('--headless=new')
            chrome_options.add_argument('--no-sandbox')
            chrome_options.add_argument('--disable-dev-shm-usage')
            chrome_options.add_argument('--disable-gpu')
            chrome_options.add_argument('--window-size=1920,1080')
            chrome_options.add_argument('--disable-blink-features=AutomationControlled')
            chrome_options.add_argument('user-agent=Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36')
            chrome_options.add_experimental_option('excludeSwitches', ['enable-automation'])
            chrome_options.add_experimental_option('useAutomationExtension', False)
            
            service = Service(ChromeDriverManager().install())
            self.driver = webdriver.Chrome(service=service, options=chrome_options)
            self.driver.implicitly_wait(10)
            print("      ✓ Browser initialized")
            return True
        except Exception as e:
            print(f"⚠️  Failed to initialize browser: {e}")
            return False
            
    def _close_driver(self):
        """Close the WebDriver."""
        if self.driver:
            try:
                self.driver.quit()
            except:
                pass
            self.driver = None

    def scrape_punters_odds(self, track: str, race_num: int, date_str: str, race_slug: str = None) -> Dict[str, List[BookmakerOdds]]:
        """
        Scrape odds from Punters.com.au Compare Odds page.
        
        Args:
            track: Track name (e.g., "Muswellbrook")
            race_num: Race number
            date_str: Date in YYYYMMDD format
            race_slug: Optional race URL slug
            
        Returns:
            Dict mapping horse name (lowercase) to list of BookmakerOdds
        """
        all_odds = {}
        
        if not self.driver:
            if not self._init_driver():
                return all_odds
        
        try:
            # Build URL - try to construct from track name
            track_slug = track.lower().replace(' ', '-')
            url = f"https://www.punters.com.au/form-guide/horses/{track_slug}-{date_str}/"
            
            # First get the race list to find the actual race URL
            self.driver.get(url)
            time.sleep(3)
            
            # Find the race link
            race_links = self.driver.find_elements(By.CSS_SELECTOR, 'a[href*="race-"]')
            race_url = None
            
            for link in race_links:
                href = link.get_attribute('href') or ''
                if f'race-{race_num}' in href.lower() or f'-{race_num}/' in href:
                    race_url = href
                    break
                    
            if not race_url:
                # Try direct URL patterns
                race_url = f"https://www.punters.com.au/form-guide/horses/{track_slug}-{date_str}/{track_slug}-race-{race_num}-race-{race_num}/"
            
            # Navigate to race page
            self.driver.get(race_url)
            time.sleep(4)
            
            # Remove any popup overlays
            self.driver.execute_script('''
                document.querySelectorAll('[class*="popup"], [class*="modal"], [class*="banner"], [class*="overlay"]')
                    .forEach(e => e.style.display = "none");
            ''')
            
            # Click Compare Odds tab
            tabs = self.driver.find_elements(By.CSS_SELECTOR, 'button, a, [role="tab"]')
            for tab in tabs:
                if 'Compare Odds' in tab.text:
                    self.driver.execute_script('arguments[0].click()', tab)
                    time.sleep(2)
                    break
            
            # Extract odds data from page text
            body = self.driver.find_element(By.TAG_NAME, 'body')
            page_text = body.text
            
            # Parse the odds table
            all_odds = self._parse_odds_from_text(page_text)
            
        except Exception as e:
            print(f"      ⚠️  Error scraping odds: {e}")
            
        return all_odds
    
    def _parse_odds_from_text(self, text: str) -> Dict[str, List[BookmakerOdds]]:
        """
        Parse odds from the page text.
        The Compare Odds format shows each horse with multiple odds in a row.
        """
        all_odds = {}
        lines = text.split('\n')
        
        current_horse = None
        odds_values = []
        
        for i, line in enumerate(lines):
            line = line.strip()
            
            # Horse name pattern: "1. Horse Name" or just number followed by name
            horse_match = re.match(r'^(\d+)\.\s*$', line)
            if horse_match and i + 1 < len(lines):
                # Next line is the horse name
                current_horse = lines[i + 1].strip()
                odds_values = []
                continue
            
            # Look for odds values (e.g., $3.30, $21, etc.)
            if current_horse and re.match(r'^\$[\d,.]+$', line):
                try:
                    odds_val = float(line.replace('$', '').replace(',', ''))
                    odds_values.append(odds_val)
                except:
                    pass
                    
            # When we have enough odds values, save them
            if current_horse and len(odds_values) >= 3:
                horse_key = current_horse.lower()
                if horse_key not in all_odds:
                    all_odds[horse_key] = []
                    
                # Map odds to bookmakers
                for j, odds_val in enumerate(odds_values[:len(self.BOOKMAKER_ORDER)]):
                    if odds_val > 0 and odds_val < 1001:  # Valid odds range
                        bookmaker = self.BOOKMAKER_ORDER[j] if j < len(self.BOOKMAKER_ORDER) else f"Bookie{j}"
                        all_odds[horse_key].append(BookmakerOdds(
                            bookmaker=bookmaker,
                            win_odds=odds_val,
                            timestamp=datetime.now().strftime('%H:%M:%S')
                        ))
                        
        return all_odds

    def get_all_bookmaker_odds(self, track: str, race_num: int, date_str: str, 
                               bookmakers: List[str] = None) -> Dict[str, List[BookmakerOdds]]:
        """
        Get odds from Punters.com.au Compare Odds feature.
        
        Args:
            track: Track name
            race_num: Race number
            date_str: Date in YYYYMMDD format
            bookmakers: Ignored - we get all available bookmakers from Punters
            
        Returns:
            Dict mapping horse name (lowercase) to list of BookmakerOdds
        """
        return self.scrape_punters_odds(track, race_num, date_str)
    
    def analyze_market(self, horses: List[Horse]) -> None:
        """
        Perform market analysis on horses with bookmaker odds.
        Updates each horse's market_analysis field.
        Calculates standout scores to identify truly best bets.
        """
        if not horses:
            return
            
        # Calculate market overround
        total_implied_prob = 0
        for horse in horses:
            if horse.odds and horse.odds > 0:
                total_implied_prob += 100 / horse.odds
                
        for horse in horses:
            if not horse.bookmaker_odds:
                continue
                
            analysis = MarketAnalysis()
            
            # Find best odds across bookmakers
            win_odds_list = [bo.win_odds for bo in horse.bookmaker_odds if bo.win_odds > 0]
            place_odds_list = [bo.place_odds for bo in horse.bookmaker_odds if bo.place_odds > 0]
            
            if win_odds_list:
                analysis.best_win_odds = max(win_odds_list)
                best_idx = win_odds_list.index(analysis.best_win_odds)
                best_bookie = horse.bookmaker_odds[best_idx].bookmaker
                
                # Clean up bookmaker name - if it's 'Punters' or similar, find actual bookmaker
                if best_bookie in ['Punters', 'Best', '']:
                    # Find the actual best odds among known bookmakers
                    known_bookies = ['TAB', 'Sportsbet', 'Ladbrokes', 'Neds', 'PointsBet', 
                                     'Unibet', 'BlueBet', 'Betr', 'bet365', 'Betfair']
                    best_known = None
                    best_known_odds = 0
                    for bo in horse.bookmaker_odds:
                        if bo.bookmaker in known_bookies and bo.win_odds > best_known_odds:
                            best_known_odds = bo.win_odds
                            best_known = bo.bookmaker
                    if best_known:
                        analysis.best_win_bookmaker = best_known
                        analysis.best_win_odds = best_known_odds
                    else:
                        analysis.best_win_bookmaker = "Best Available"
                else:
                    analysis.best_win_bookmaker = best_bookie
                
                analysis.average_odds = statistics.mean(win_odds_list)
                analysis.odds_range = max(win_odds_list) - min(win_odds_list)
                analysis.implied_probability = 100 / analysis.average_odds if analysis.average_odds > 0 else 0
                
                # Determine if favourite
                all_avg_odds = []
                for h in horses:
                    if h.bookmaker_odds:
                        h_odds = [bo.win_odds for bo in h.bookmaker_odds if bo.win_odds > 0]
                        if h_odds:
                            all_avg_odds.append((h.name, statistics.mean(h_odds)))
                            
                if all_avg_odds:
                    all_avg_odds.sort(key=lambda x: x[1])
                    if all_avg_odds[0][0] == horse.name:
                        analysis.is_favourite = True
                        
                # Bookmaker consensus (how tight are the odds?)
                if len(win_odds_list) > 1:
                    cv = statistics.stdev(win_odds_list) / analysis.average_odds if analysis.average_odds > 0 else 0
                    if cv < 0.05:
                        analysis.bookmaker_consensus = "Strong"
                    elif cv < 0.15:
                        analysis.bookmaker_consensus = "Moderate"
                    else:
                        analysis.bookmaker_consensus = "Mixed"
                else:
                    analysis.bookmaker_consensus = "Single source"
                    
                # Value bet detection - only if best odds significantly higher than average (20%+)
                if analysis.best_win_odds > analysis.average_odds * 1.2:
                    analysis.is_value_bet = True
                    
            if place_odds_list:
                analysis.best_place_odds = max(place_odds_list)
                best_place_idx = place_odds_list.index(analysis.best_place_odds)
                analysis.best_place_bookmaker = horse.bookmaker_odds[best_place_idx].bookmaker
                
            horse.market_analysis = analysis
            
            # Update horse's main odds with best odds
            if analysis.best_win_odds > 0:
                horse.odds = analysis.best_win_odds
        
        # Now calculate standout scores by comparing horses within the race
        self._calculate_standout_scores(horses)
    
    def _calculate_standout_scores(self, horses: List[Horse]) -> None:
        """
        Calculate how much each horse stands out compared to others in the race.
        Updates standout_score, is_best_bet, and race_rank fields.
        
        A horse is marked as a "best bet" only if:
        1. It's ranked #1 in the race by score
        2. Has a significant score gap to the 2nd place horse (>20% better)
        3. Has market support (favourite or short odds)
        4. Has strong/moderate bookmaker consensus
        """
        if not horses:
            return
        
        # Sort horses by score (highest first)
        horses_with_scores = [(h, h.score) for h in horses if h.score > 0]
        horses_with_scores.sort(key=lambda x: x[1], reverse=True)
        
        if not horses_with_scores:
            return
        
        # Calculate field stats
        scores = [h.score for h in horses if h.score > 0]
        if not scores:
            return
            
        avg_score = statistics.mean(scores)
        max_score = max(scores)
        min_score = min(scores)
        score_range = max_score - min_score if max_score != min_score else 1
        
        # Assign race ranks and calculate standout scores
        for rank, (horse, score) in enumerate(horses_with_scores, 1):
            if horse.market_analysis:
                horse.market_analysis.race_rank = rank
                
                # Standout score = how much better than average (0-100 scale)
                if score_range > 0:
                    # Normalize: 50 = average, 100 = max, 0 = min
                    horse.market_analysis.standout_score = ((score - min_score) / score_range) * 100
                else:
                    horse.market_analysis.standout_score = 50
        
        # Determine if top pick is a "best bet"
        if len(horses_with_scores) >= 2:
            top_horse, top_score = horses_with_scores[0]
            second_horse, second_score = horses_with_scores[1]
            
            # Calculate gap to second place
            gap_to_second = (top_score - second_score) / second_score if second_score > 0 else 0
            
            if top_horse.market_analysis:
                ma = top_horse.market_analysis
                
                # Best bet criteria:
                # 1. Must be ranked #1
                # 2. Score gap to 2nd must be >15%
                # 3. Must have decent odds (not a massive outsider)
                # 4. Prefer if favourite or strong consensus
                is_best = False
                
                if gap_to_second >= 0.15:  # 15% better than second place
                    is_best = True
                elif gap_to_second >= 0.10 and ma.is_favourite:  # 10% gap + favourite
                    is_best = True
                elif gap_to_second >= 0.10 and ma.bookmaker_consensus in ["Strong", "Moderate"]:
                    is_best = True
                elif ma.is_favourite and ma.standout_score >= 75:  # Clear favourite with high score
                    is_best = True
                
                # Don't mark longshots as best bets
                if ma.average_odds > 15:
                    is_best = False
                    
                ma.is_best_bet = is_best
                
    def close(self):
        """Clean up resources."""
        self._close_driver()


class PuntersFormAnalyzer:
    """
    Scrapes and analyzes horse racing form from Punters.com.au
    """
    
    BASE_URL = "https://www.punters.com.au"
    FORM_GUIDE_URL = f"{BASE_URL}/form-guide/"
    
    # Australian states for filtering
    AU_STATES = ['VIC', 'NSW', 'QLD', 'SA', 'WA', 'TAS', 'NT', 'ACT']
    
    def __init__(self, target_date: str = None):
        """
        Initialize the analyzer.
        
        Args:
            target_date: Optional date string in YYYYMMDD format. If not provided, uses today.
        """
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
            'Accept-Language': 'en-AU,en-US;q=0.9,en;q=0.8',
            'Cache-Control': 'no-cache',
            'Pragma': 'no-cache',
        })
        self.today = target_date if target_date else date.today().strftime('%Y%m%d')
        
    def get_todays_meetings(self) -> list:
        """
        Fetches today's Australian race meetings from the form guide.
        Returns list of meeting URLs.
        """
        # Parse the target date for display
        try:
            display_date = datetime.strptime(self.today, '%Y%m%d').strftime('%A, %d %B %Y')
        except:
            display_date = self.today
            
        print(f"\n{'='*60}")
        print(f"Fetching Australian race meetings for {display_date}")
        print(f"{'='*60}\n")
        
        meetings = []
        all_found_dates = set()
        
        try:
            # Scrape the main form guide page and homepage for race links
            pages_to_check = [
                self.FORM_GUIDE_URL,
                self.BASE_URL
            ]
            
            for page_url in pages_to_check:
                try:
                    response = self.session.get(page_url, timeout=30)
                    response.raise_for_status()
                    
                    soup = BeautifulSoup(response.text, 'html.parser')
                    
                    # Look for race meeting links
                    # Format: /form-guide/horses/trackname-YYYYMMDD/race-name-race-N/
                    meeting_pattern = re.compile(r'/form-guide/horses/([a-z\-]+)-(\d{8})/')
                    
                    seen_meetings = set()
                    
                    for link in soup.find_all('a', href=True):
                        href = link.get('href', '')
                        match = meeting_pattern.search(href)
                        
                        if match:
                            track_slug = match.group(1)
                            meeting_date = match.group(2)
                            all_found_dates.add(meeting_date)
                            
                            # Get meetings for our target date
                            if meeting_date == self.today:
                                meeting_key = track_slug
                                
                                if meeting_key not in seen_meetings:
                                    seen_meetings.add(meeting_key)
                                    
                                    # Extract state from link text or parent element
                                    state = self._extract_state(link)
                                    
                                    # If no state found, infer from track name
                                    if not state or state not in self.AU_STATES:
                                        state = self._infer_state_from_track(track_slug)
                                    
                                    # Only include Australian tracks
                                    if state in self.AU_STATES and self._is_australian_track(track_slug):
                                        track_name = track_slug.replace('-', ' ').title()
                                        if not any(m['slug'] == track_slug for m in meetings):
                                            meetings.append({
                                                'track': track_name,
                                                'state': state,
                                                'slug': track_slug,
                                                'date': meeting_date
                                            })
                except Exception as e:
                    print(f"Error fetching {page_url}: {e}")
                    continue
            
            # If no meetings found for today, try the sitemap method
            if not meetings:
                print("Trying direct track URL method...")
                meetings = self._get_meetings_from_sitemap()
            
            # If still no meetings, check if there are races on other dates
            if not meetings and all_found_dates:
                print(f"\nNo races found for {self.today}")
                print(f"Found races for these dates: {sorted(all_found_dates)}")
                
                # Auto-select the nearest future date with races
                future_dates = sorted([d for d in all_found_dates if d >= self.today])
                if future_dates:
                    nearest_date = future_dates[0]
                    print(f"\n🔄 Switching to nearest race day: {nearest_date}")
                    self.today = nearest_date
                    return self.get_todays_meetings()  # Recursive call with new date
                
        except requests.RequestException as e:
            print(f"Error fetching meetings: {e}")
            
        print(f"Found {len(meetings)} Australian meetings")
        for m in meetings:
            print(f"  - {m['track']} ({m['state']})")
            
        return meetings
    
    def _infer_state_from_track(self, track_slug: str) -> str:
        """Infer state from track name."""
        track_states = {
            'randwick': 'NSW', 'rosehill': 'NSW', 'canterbury': 'NSW', 'warwick-farm': 'NSW',
            'royal-randwick': 'NSW', 'gosford': 'NSW', 'newcastle': 'NSW', 'kembla-grange': 'NSW',
            'wyong': 'NSW', 'hawkesbury': 'NSW', 'scone': 'NSW', 'muswellbrook': 'NSW',
            'tamworth': 'NSW', 'grafton': 'NSW', 'coffs-harbour': 'NSW', 'port-macquarie': 'NSW',
            'flemington': 'VIC', 'caulfield': 'VIC', 'moonee-valley': 'VIC', 'sandown': 'VIC',
            'ballarat': 'VIC', 'geelong': 'VIC', 'bendigo': 'VIC', 'mornington': 'VIC',
            'pakenham': 'VIC', 'cranbourne': 'VIC', 'yarra-valley': 'VIC', 'kilmore': 'VIC',
            'werribee': 'VIC', 'sale': 'VIC', 'wangaratta': 'VIC', 'echuca': 'VIC',
            'eagle-farm': 'QLD', 'doomben': 'QLD', 'gold-coast': 'QLD', 'sunshine-coast': 'QLD',
            'ipswich': 'QLD', 'toowoomba': 'QLD', 'rockhampton': 'QLD', 'townsville': 'QLD',
            'cairns': 'QLD', 'mackay': 'QLD',
            'morphettville': 'SA', 'adelaide': 'SA', 'murray-bridge': 'SA', 'gawler': 'SA',
            'ascot': 'WA', 'belmont-park': 'WA', 'pinjarra': 'WA', 'bunbury': 'WA',
            'launceston': 'TAS', 'hobart': 'TAS', 'devonport': 'TAS',
            'darwin': 'NT', 'alice-springs': 'NT',
            'canberra': 'ACT',
        }
        return track_states.get(track_slug, '')
    
    def _is_australian_track(self, track_slug: str) -> bool:
        """Check if a track is in Australia."""
        # Known Australian tracks
        au_tracks = {
            'randwick', 'rosehill', 'canterbury', 'warwick-farm', 'royal-randwick', 
            'gosford', 'newcastle', 'kembla-grange', 'wyong', 'hawkesbury', 'scone', 
            'muswellbrook', 'tamworth', 'grafton', 'coffs-harbour', 'port-macquarie',
            'flemington', 'caulfield', 'moonee-valley', 'sandown', 'ballarat', 'geelong', 
            'bendigo', 'mornington', 'pakenham', 'cranbourne', 'yarra-valley', 'kilmore',
            'werribee', 'sale', 'wangaratta', 'echuca', 'eagle-farm', 'doomben', 
            'gold-coast', 'sunshine-coast', 'ipswich', 'toowoomba', 'rockhampton', 
            'townsville', 'cairns', 'mackay', 'morphettville', 'adelaide', 'murray-bridge', 
            'gawler', 'ascot', 'belmont-park', 'pinjarra', 'bunbury', 'launceston', 
            'hobart', 'devonport', 'darwin', 'alice-springs', 'canberra'
        }
        return track_slug.lower() in au_tracks
    
    def _is_international_track(self, track_slug: str) -> bool:
        """Check if a track is international (non-Australian)."""
        # Known international track patterns
        intl_patterns = ['uk', 'fr', 'tr', 'jp', 'sg', 'hk', 'usa', 'ire', 'nz', 'uae']
        track_lower = track_slug.lower()
        
        for pattern in intl_patterns:
            if pattern in track_lower or track_lower.endswith(f'-{pattern}'):
                return True
        
        # Known international tracks
        intl_tracks = {
            'ayr', 'wolverhampton', 'hereford', 'pau', 'adana', 'sanliurfa', 'ohi',
            'sha-tin', 'happy-valley', 'meydan', 'santa-anita', 'churchill-downs'
        }
        return track_slug.lower() in intl_tracks
    
    def _extract_state(self, element) -> str:
        """Extract state abbreviation from element or its context."""
        # Check the element text and parent text for state abbreviations
        text = element.get_text() if element else ""
        
        for state in self.AU_STATES:
            if state in text.upper():
                return state
                
        # Check parent elements
        parent = element.parent if element else None
        for _ in range(5):
            if parent:
                parent_text = parent.get_text() if hasattr(parent, 'get_text') else str(parent)
                for state in self.AU_STATES:
                    if state in parent_text.upper():
                        return state
                parent = parent.parent if hasattr(parent, 'parent') else None
                
        return ""
    
    def _get_meetings_from_sitemap(self) -> list:
        """Alternative method to get today's meetings."""
        meetings = []
        
        # Common Australian tracks to check
        common_tracks = [
            ('randwick', 'NSW'), ('flemington', 'VIC'), ('rosehill', 'NSW'),
            ('caulfield', 'VIC'), ('moonee-valley', 'VIC'), ('eagle-farm', 'QLD'),
            ('doomben', 'QLD'), ('morphettville', 'SA'), ('ascot', 'WA'),
            ('belmont-park', 'WA'), ('sandown', 'VIC'), ('canterbury', 'NSW'),
            ('warwick-farm', 'NSW'), ('royal-randwick', 'NSW'), ('gold-coast', 'QLD'),
            ('sunshine-coast', 'QLD'), ('ipswich', 'QLD'), ('toowoomba', 'QLD'),
            ('gosford', 'NSW'), ('newcastle', 'NSW'), ('kembla-grange', 'NSW'),
            ('wyong', 'NSW'), ('hawkesbury', 'NSW'), ('scone', 'NSW'),
            ('ballarat', 'VIC'), ('geelong', 'VIC'), ('bendigo', 'VIC'),
            ('mornington', 'VIC'), ('pakenham', 'VIC'), ('cranbourne', 'VIC'),
            ('yarra-valley', 'VIC'), ('kilmore', 'VIC'), ('werribee', 'VIC'),
            ('muswellbrook', 'NSW'), ('tamworth', 'NSW'), ('grafton', 'NSW'),
            ('adelaide', 'SA'), ('murray-bridge', 'SA'), ('gawler', 'SA'),
            ('launceston', 'TAS'), ('hobart', 'TAS'), ('devonport', 'TAS'),
            ('darwin', 'NT'), ('alice-springs', 'NT'), ('canberra', 'ACT'),
        ]
        
        for track_slug, state in common_tracks:
            url = f"{self.BASE_URL}/form-guide/horses/{track_slug}-{self.today}/"
            try:
                response = self.session.head(url, timeout=5, allow_redirects=True)
                if response.status_code == 200:
                    meetings.append({
                        'track': track_slug.replace('-', ' ').title(),
                        'state': state,
                        'slug': track_slug,
                        'date': self.today
                    })
            except:
                continue
                
        return meetings
    
    def get_race_urls(self, meeting: dict) -> list:
        """Get all race URLs for a meeting."""
        race_urls = []
        
        # First, try to find race URLs from the form guide pages
        pages_to_check = [
            self.FORM_GUIDE_URL,
            self.BASE_URL
        ]
        
        race_pattern = re.compile(
            rf"/form-guide/horses/{meeting['slug']}-{meeting['date']}/([^/]+)-race-(\d+)/"
        )
        
        for page_url in pages_to_check:
            try:
                response = self.session.get(page_url, timeout=30)
                if response.status_code != 200:
                    continue
                    
                soup = BeautifulSoup(response.text, 'html.parser')
                
                for link in soup.find_all('a', href=True):
                    href = link.get('href', '')
                    match = race_pattern.search(href)
                    if match:
                        full_url = f"{self.BASE_URL}{href}" if not href.startswith('http') else href
                        race_num = int(match.group(2))
                        if not any(r['race_number'] == race_num for r in race_urls):
                            race_urls.append({
                                'url': full_url,
                                'race_number': race_num
                            })
            except Exception as e:
                continue
        
        # If we found some races, also try to find races 1-12 by constructing URLs
        if race_urls:
            # Use first race URL as template
            template_url = race_urls[0]['url']
            found_races = {r['race_number'] for r in race_urls}
            
            for race_num in range(1, 13):
                if race_num not in found_races:
                    # Try to construct URL by replacing race number
                    test_url = re.sub(r'race-\d+', f'race-{race_num}', template_url)
                    try:
                        response = self.session.head(test_url, timeout=5, allow_redirects=True)
                        if response.status_code == 200:
                            race_urls.append({
                                'url': test_url,
                                'race_number': race_num
                            })
                    except:
                        continue
        else:
            # If no races found, try constructing common URL patterns
            # Try race-1 through race-12 with common race name patterns
            common_race_slugs = [
                'maiden-plate',
                'benchmark-58-handicap',
                'benchmark-64-handicap',
                'class-1-handicap',
                'class-2-handicap',
                'maiden-handicap',
                'fillies-and-mares-maiden-plate'
            ]
            
            for race_num in range(1, 13):
                for slug in common_race_slugs:
                    test_url = f"{self.BASE_URL}/form-guide/horses/{meeting['slug']}-{meeting['date']}/{slug}-race-{race_num}/"
                    try:
                        response = self.session.head(test_url, timeout=3, allow_redirects=True)
                        if response.status_code == 200:
                            race_urls.append({
                                'url': test_url,
                                'race_number': race_num
                            })
                            break  # Found this race, move to next
                    except:
                        continue
        
        # Sort by race number
        race_urls.sort(key=lambda x: x['race_number'])
        
        return race_urls
    
    def parse_race(self, race_url: str, meeting: dict) -> Optional[Race]:
        """
        Parse a single race page and extract horse form data.
        """
        try:
            response = self.session.get(race_url, timeout=30)
            response.raise_for_status()
            
            soup = BeautifulSoup(response.text, 'html.parser')
            page_text = response.text
            
            # Extract race details
            race_number = self._extract_race_number(race_url)
            race_name = self._extract_race_name(soup, race_url)
            
            # Try to get distance
            distance = self._extract_distance(soup)
            
            # Track condition
            track_condition = self._extract_track_condition(soup)
            
            # Race time
            race_time = self._extract_race_time(soup)
            
            # Extract horses - try multiple methods
            horses = []
            
            # Method 1: Look for JSON data in script tags or page content
            horses = self._extract_horses_from_json(page_text)
            
            # Method 2: Parse from page structure
            if not horses:
                horses = self._extract_horses_from_html(soup, page_text)
            
            if not horses:
                return None
            
            # Extract race class from race name AND URL
            race_class = self._extract_race_class(race_name)
            if race_class == "Open":
                # Try to get from URL as well
                race_class = self._extract_race_class_from_url(race_url)
                
            race = Race(
                track=meeting['track'],
                state=meeting['state'],
                race_number=race_number,
                race_name=race_name,
                distance=distance,
                race_time=race_time,
                track_condition=track_condition,
                prize_money="",
                race_class=race_class,
                horses=horses
            )
            
            return race
            
        except Exception as e:
            print(f"Error parsing race {race_url}: {e}")
            return None
    
    def _extract_race_name(self, soup, url: str) -> str:
        """Extract race name from page or URL."""
        # Try to find from title or heading
        title = soup.find('title')
        if title:
            text = title.get_text(strip=True)
            # Remove site name and extras
            if '|' in text:
                text = text.split('|')[0].strip()
            if text:
                return text
        
        # Extract from URL
        match = re.search(r'/([^/]+)-race-\d+/?$', url)
        if match:
            return match.group(1).replace('-', ' ').title()
        
        return f"Race {self._extract_race_number(url)}"
    
    def _extract_race_class(self, race_name: str) -> str:
        """Extract race class from race name (e.g., Maiden, BM65, Class 1)."""
        name_lower = race_name.lower()
        
        # Check for Maiden races
        if 'maiden' in name_lower:
            return "Maiden"
        
        # Check for benchmark races (BM55, BM65, etc.)
        bm_match = re.search(r'bm\s*(\d+)', name_lower)
        if bm_match:
            return f"BM{bm_match.group(1)}"
        
        # Check for Class races
        class_match = re.search(r'class\s*(\d+)', name_lower)
        if class_match:
            return f"Class {class_match.group(1)}"
        
        # Check for Group/Listed races
        if 'group 1' in name_lower or 'g1' in name_lower:
            return "Group 1"
        if 'group 2' in name_lower or 'g2' in name_lower:
            return "Group 2"
        if 'group 3' in name_lower or 'g3' in name_lower:
            return "Group 3"
        if 'listed' in name_lower:
            return "Listed"
        
        # Check for Handicap
        if 'handicap' in name_lower or 'hcp' in name_lower:
            return "Handicap"
            
        # Check for 2yo/3yo restricted races
        if '2yo' in name_lower or '2 yo' in name_lower or '2-yo' in name_lower:
            return "2YO"
        if '3yo' in name_lower or '3 yo' in name_lower or '3-yo' in name_lower:
            return "3YO"
        
        return "Open"
    
    def _extract_race_class_from_url(self, url: str) -> str:
        """Extract race class from URL slug."""
        url_lower = url.lower()
        
        # Check for Maiden in URL
        if 'maiden' in url_lower:
            return "Maiden"
        
        # Check for benchmark in URL (bm-65, bm65, benchmark-65, etc.)
        bm_match = re.search(r'(?:bm|benchmark)[_-]?(\d+)', url_lower)
        if bm_match:
            return f"BM{bm_match.group(1)}"
        
        # Check for class in URL
        class_match = re.search(r'class[_-]?(\d+)', url_lower)
        if class_match:
            return f"Class {class_match.group(1)}"
        
        # Check for handicap
        if 'handicap' in url_lower or 'hcp' in url_lower:
            return "Handicap"
        
        # Check for plate
        if 'plate' in url_lower and 'maiden' not in url_lower:
            return "Plate"
        
        return "Open"
    
    def _extract_horses_from_json(self, page_text: str) -> list:
        """Extract horse data from embedded JSON in page."""
        horses = []
        
        # Method 1: Parse JSON-LD structured data
        soup = BeautifulSoup(page_text, 'html.parser')
        scripts = soup.find_all('script', type='application/ld+json')
        
        for script in scripts:
            if script.string:
                try:
                    data = json.loads(script.string)
                    performers = data.get('performer', [])
                    if performers:
                        for i, p in enumerate(performers, 1):
                            name = p.get('name', '')
                            # Parse "Horse Name - J: Jockey - T: Trainer" format
                            match = re.match(r'^(.+?)\s+-\s+J:\s+(.+?)\s+-\s+T:\s+(.+)$', name)
                            if match:
                                horse_name = match.group(1).strip()
                                jockey = match.group(2).strip()
                                trainer = match.group(3).strip()
                                
                                horses.append(Horse(
                                    number=i,
                                    name=horse_name,
                                    barrier=i,
                                    weight=0,
                                    jockey=jockey,
                                    trainer=trainer,
                                    career_starts=0,
                                    career_wins=0,
                                    career_places=0,
                                    last_5_runs="",
                                    win_percentage=0,
                                    place_percentage=0,
                                    odds=99.0,
                                    days_since_last_run=None,
                                    track_wins=0,
                                    distance_wins=0
                                ))
                        if horses:
                            return horses
                except (json.JSONDecodeError, TypeError):
                    continue
        
        # Method 2: Direct regex pattern for performer format
        if not horses:
            matches = re.findall(
                r'"name":"([^"]+)\s+-\s+J:\s+([^"]+)\s+-\s+T:\s+([^"]+)"',
                page_text
            )
            for i, (horse_name, jockey, trainer) in enumerate(matches, 1):
                horses.append(Horse(
                    number=i,
                    name=horse_name.strip(),
                    barrier=i,
                    weight=0,
                    jockey=jockey.strip(),
                    trainer=trainer.strip(),
                    career_starts=0,
                    career_wins=0,
                    career_places=0,
                    last_5_runs="",
                    win_percentage=0,
                    place_percentage=0,
                    odds=99.0,
                    days_since_last_run=None,
                    track_wins=0,
                    distance_wins=0
                ))
        
        # Method 3: Look for various JSON patterns that might contain runner data
        if not horses:
            patterns = [
                r'"runners"\s*:\s*\[(.*?)\]',
                r'"horses"\s*:\s*\[(.*?)\]',
                r'"entries"\s*:\s*\[(.*?)\]',
            ]
            
            for pattern in patterns:
                matches = re.findall(pattern, page_text, re.DOTALL)
                for match in matches:
                    try:
                        data = json.loads(f'[{match}]')
                        for r in data:
                            if isinstance(r, dict):
                                horse = self._parse_runner_json(r)
                                if horse and horse.name:
                                    horses.append(horse)
                        if horses:
                            return horses
                    except (json.JSONDecodeError, TypeError):
                        continue
        
        return horses
    
    def _extract_horses_from_html(self, soup, page_text: str) -> list:
        """Extract horse data from HTML content."""
        horses = []
        
        # Method 1: Look for numbered horses in text
        # Pattern: "1. Horse Name" or "1 Horse Name"
        text_content = soup.get_text(' ', strip=True)
        
        # Find horse patterns
        horse_patterns = [
            r'(\d{1,2})\.\s+([A-Z][a-zA-Z\'\s\-]+?)(?:\s+\(|\s+\d|\s+barrier|\s+$|\s+[A-Z]{2,})',
            r'#(\d{1,2})\s+([A-Z][a-zA-Z\'\s\-]+?)(?:\s+\(|\s+\d|\s+barrier)',
        ]
        
        seen_numbers = set()
        for pattern in horse_patterns:
            matches = re.findall(pattern, text_content, re.IGNORECASE)
            for num, name in matches:
                num = int(num)
                name = name.strip()
                if num not in seen_numbers and 1 <= num <= 24 and len(name) > 2:
                    seen_numbers.add(num)
                    horses.append(Horse(
                        number=num,
                        name=name,
                        barrier=num,
                        weight=0,
                        jockey="",
                        trainer="",
                        career_starts=0,
                        career_wins=0,
                        career_places=0,
                        last_5_runs="",
                        win_percentage=0,
                        place_percentage=0,
                        odds=99.0,
                        days_since_last_run=None,
                        track_wins=0,
                        distance_wins=0
                    ))
        
        # Sort by number
        horses.sort(key=lambda h: h.number)
        
        # Method 2: Look for gear changes section which lists horses
        if not horses:
            gear_section = re.search(r'Gear Changes(.*?)(?:Runner Comments|$)', text_content, re.DOTALL | re.IGNORECASE)
            if gear_section:
                gear_text = gear_section.group(1)
                matches = re.findall(r'(\d{1,2})\.\s+([A-Za-z\'\s\-]+)', gear_text)
                for num, name in matches:
                    num = int(num)
                    name = name.strip()
                    if 1 <= num <= 24 and len(name) > 2:
                        horses.append(Horse(
                            number=num,
                            name=name,
                            barrier=num,
                            weight=0,
                            jockey="",
                            trainer="",
                            career_starts=0,
                            career_wins=0,
                            career_places=0,
                            last_5_runs="",
                            win_percentage=0,
                            place_percentage=0,
                            odds=99.0,
                            days_since_last_run=None,
                            track_wins=0,
                            distance_wins=0
                        ))
        
        return horses
    
    def _extract_race_number(self, url: str) -> int:
        """Extract race number from URL."""
        match = re.search(r'race-(\d+)', url)
        return int(match.group(1)) if match else 0
    
    def _extract_text(self, soup, tags: list, contains: str = None) -> str:
        """Extract text from soup by tag."""
        for tag in tags:
            elements = soup.find_all(tag)
            for elem in elements:
                text = elem.get_text(strip=True)
                if contains is None or contains.lower() in text.lower():
                    return text
        return ""
    
    def _extract_distance(self, soup) -> int:
        """Extract race distance in meters."""
        # Look for distance pattern like "1200m" or "1200 m"
        text = soup.get_text()
        match = re.search(r'(\d{3,4})\s*m(?:etres?)?', text, re.IGNORECASE)
        return int(match.group(1)) if match else 0
    
    def _extract_track_condition(self, soup) -> str:
        """Extract track condition."""
        conditions = ['Heavy', 'Soft', 'Good', 'Firm', 'Synthetic']
        text = soup.get_text()
        
        for cond in conditions:
            pattern = rf'{cond}\s*\d*'
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                return match.group()
        return "Unknown"
    
    def _extract_race_time(self, soup) -> str:
        """Extract race time."""
        time_pattern = re.compile(r'\d{1,2}:\d{2}(?:\s*(?:am|pm))?', re.IGNORECASE)
        text = soup.get_text()
        match = time_pattern.search(text)
        return match.group() if match else ""
    
    def _extract_horses(self, soup) -> list:
        """Extract horse data from race page."""
        horses = []
        
        # Try to find the runner data in script tags (JSON data)
        scripts = soup.find_all('script')
        for script in scripts:
            if script.string and 'runners' in script.string.lower():
                try:
                    # Look for JSON data
                    json_match = re.search(r'\{.*"runners".*\}', script.string, re.DOTALL)
                    if json_match:
                        data = json.loads(json_match.group())
                        runners = data.get('runners', [])
                        for r in runners:
                            horse = self._parse_runner_json(r)
                            if horse:
                                horses.append(horse)
                        if horses:
                            return horses
                except:
                    continue
        
        # Fallback: Parse HTML table/div structure
        # Look for runner rows
        runner_elements = soup.find_all(['tr', 'div'], class_=re.compile(r'runner|horse|entry', re.I))
        
        for elem in runner_elements:
            horse = self._parse_runner_html(elem)
            if horse:
                horses.append(horse)
        
        # If still no horses, try alternative parsing
        if not horses:
            horses = self._parse_runners_alternative(soup)
            
        return horses
    
    def _parse_runner_json(self, data: dict) -> Optional[Horse]:
        """Parse runner data from JSON."""
        try:
            # Calculate win/place percentages
            starts = data.get('careerStarts', 0) or data.get('starts', 0) or 1
            wins = data.get('careerWins', 0) or data.get('wins', 0) or 0
            places = data.get('careerPlaces', 0) or data.get('places', 0) or 0
            
            win_pct = (wins / starts * 100) if starts > 0 else 0
            place_pct = ((wins + places) / starts * 100) if starts > 0 else 0
            
            # Get odds
            odds = data.get('winOdds', 0) or data.get('odds', 0) or 99.0
            if isinstance(odds, str):
                try:
                    odds = float(odds.replace('$', ''))
                except:
                    odds = 99.0
            
            return Horse(
                number=data.get('runnerNumber', 0) or data.get('number', 0),
                name=data.get('runnerName', '') or data.get('name', ''),
                barrier=data.get('barrier', 0),
                weight=data.get('weight', 0) or data.get('handicapWeight', 0),
                jockey=data.get('jockey', {}).get('name', '') if isinstance(data.get('jockey'), dict) else data.get('jockeyName', ''),
                trainer=data.get('trainer', {}).get('name', '') if isinstance(data.get('trainer'), dict) else data.get('trainerName', ''),
                career_starts=starts,
                career_wins=wins,
                career_places=places,
                last_5_runs=data.get('last5Runs', '') or data.get('formString', ''),
                win_percentage=win_pct,
                place_percentage=place_pct,
                odds=odds,
                days_since_last_run=data.get('daysSinceLastRun'),
                track_wins=data.get('trackWins', 0),
                distance_wins=data.get('distanceWins', 0)
            )
        except Exception as e:
            return None
    
    def _parse_runner_html(self, element) -> Optional[Horse]:
        """Parse runner data from HTML element."""
        try:
            text = element.get_text(' ', strip=True)
            
            # Extract horse number
            num_match = re.search(r'^(\d+)[\.\s]', text)
            if not num_match:
                return None
            number = int(num_match.group(1))
            
            # Try to extract other fields
            # This is a simplified parser - real implementation would need
            # to handle specific HTML structure
            
            # Look for name (usually follows number)
            name_match = re.search(r'^\d+[\.\s]+([A-Za-z\s\'\-]+)', text)
            name = name_match.group(1).strip() if name_match else f"Horse {number}"
            
            # Extract barrier
            barrier_match = re.search(r'barrier\s*(\d+)', text, re.I)
            barrier = int(barrier_match.group(1)) if barrier_match else number
            
            # Extract odds
            odds_match = re.search(r'\$?([\d.]+)', text)
            odds = float(odds_match.group(1)) if odds_match else 99.0
            
            # Extract form string
            form_match = re.search(r'\b([0-9x]{1,10})\b', text)
            form = form_match.group(1) if form_match else ""
            
            return Horse(
                number=number,
                name=name,
                barrier=barrier,
                weight=0,
                jockey="",
                trainer="",
                career_starts=0,
                career_wins=0,
                career_places=0,
                last_5_runs=form,
                win_percentage=0,
                place_percentage=0,
                odds=odds,
                days_since_last_run=None,
                track_wins=0,
                distance_wins=0
            )
        except:
            return None
    
    def _parse_runners_alternative(self, soup) -> list:
        """Alternative method to parse runners from page."""
        horses = []
        
        # Look for any elements containing horse-like data
        all_text = soup.get_text()
        
        # Pattern: Number. Horse Name
        pattern = re.compile(r'(\d+)\.\s+([A-Z][a-z\']+(?:\s+[A-Z][a-z\']+)*)')
        matches = pattern.findall(all_text)
        
        seen = set()
        for num, name in matches:
            if name not in seen and len(name) > 2:
                seen.add(name)
                horses.append(Horse(
                    number=int(num),
                    name=name.strip(),
                    barrier=int(num),
                    weight=0,
                    jockey="",
                    trainer="",
                    career_starts=0,
                    career_wins=0,
                    career_places=0,
                    last_5_runs="",
                    win_percentage=0,
                    place_percentage=0,
                    odds=99.0,
                    days_since_last_run=None,
                    track_wins=0,
                    distance_wins=0
                ))
        
        return horses
    
    def calculate_winning_chance(self, horse: Horse, race: Race) -> float:
        """
        Calculate a winning chance score for a horse based on available form factors.
        Higher score = better chance of winning.
        
        Note: Full form data (career stats, recent runs, odds) requires JavaScript
        rendering which is not available with basic HTTP requests. The scoring here
        uses the data we can extract from the static HTML.
        
        Factors considered:
        1. Recent form (last 5 runs) - if available
        2. Career win percentage - if available
        3. Career place percentage - if available
        4. Current odds (market indicator) - if available
        5. Barrier position
        6. Track/distance form - if available
        7. Days since last run (fitness indicator) - if available
        """
        score = 0.0
        
        # 1. Recent form analysis (0-30 points)
        if horse.last_5_runs:
            form_score = 0
            for i, char in enumerate(horse.last_5_runs[:5]):
                weight = 5 - i  # More recent = more weight
                if char == '1':
                    form_score += 6 * weight
                elif char == '2':
                    form_score += 4 * weight
                elif char == '3':
                    form_score += 2 * weight
                elif char == '4':
                    form_score += 1 * weight
                elif char.lower() == 'x':  # Spell/break
                    form_score += 0
            score += min(form_score, 30)
        
        # 2. Career win percentage (0-20 points)
        if horse.win_percentage > 0:
            score += min(horse.win_percentage * 0.8, 20)
        
        # 3. Career place percentage (0-10 points)
        if horse.place_percentage > 0:
            score += min(horse.place_percentage * 0.2, 10)
        
        # 4. Market odds indicator (0-25 points)
        # Lower odds = higher market confidence
        if horse.odds > 0 and horse.odds < 99:
            if horse.odds <= 2.0:
                score += 25
            elif horse.odds <= 3.0:
                score += 22
            elif horse.odds <= 4.0:
                score += 18
            elif horse.odds <= 6.0:
                score += 14
            elif horse.odds <= 10.0:
                score += 10
            elif horse.odds <= 15.0:
                score += 6
            elif horse.odds <= 25.0:
                score += 3
            else:
                score += 1
        
        # 5. Barrier position (0-10 points)
        # Middle barriers generally favored, inside okay, outside less favorable
        if horse.barrier > 0:
            if horse.barrier <= 4:
                score += 8
            elif horse.barrier <= 8:
                score += 10
            elif horse.barrier <= 12:
                score += 6
            else:
                score += 3
        else:
            # Use runner number as barrier proxy
            if horse.number <= 4:
                score += 8
            elif horse.number <= 8:
                score += 10
            elif horse.number <= 12:
                score += 6
            else:
                score += 3
        
        # 6. Track/distance wins (0-10 points)
        if horse.track_wins > 0:
            score += min(horse.track_wins * 3, 5)
        if horse.distance_wins > 0:
            score += min(horse.distance_wins * 3, 5)
        
        # 7. Fitness indicator (0-5 points)
        if horse.days_since_last_run:
            if 14 <= horse.days_since_last_run <= 35:
                score += 5  # Ideal range
            elif 7 <= horse.days_since_last_run <= 50:
                score += 3
            else:
                score += 1
        
        return round(score, 2)
    
    def _calculate_race_standouts(self, horses: List[Horse], race_class: str = "") -> None:
        """
        Calculate standout scores for horses within a race.
        Must be called AFTER scores are calculated.
        
        A horse is a "best bet" ONLY if:
        - Strong favourite (<=2.00 odds) with 8+ point gap to second
        - Or very short favourite (<=1.80) with 6+ point gap
        - NOT a maiden race (maidens excluded from best bets)
        Aim for 2-4 best bets per day max.
        """
        if not horses or len(horses) < 2:
            return
        
        # Sort by score
        sorted_horses = sorted(horses, key=lambda h: h.score, reverse=True)
        scores = [h.score for h in sorted_horses if h.score > 0]
        
        if not scores or len(scores) < 2:
            return
        
        avg_score = statistics.mean(scores)
        max_score = max(scores)
        min_score = min(scores)
        score_range = max_score - min_score if max_score != min_score else 1
        
        # Assign race ranks and standout scores
        for rank, horse in enumerate(sorted_horses, 1):
            if horse.market_analysis:
                horse.market_analysis.race_rank = rank
                
                # Standout score: 0 = worst, 100 = best in race
                if score_range > 0:
                    horse.market_analysis.standout_score = ((horse.score - min_score) / score_range) * 100
                else:
                    horse.market_analysis.standout_score = 50
        
        # Check if #1 pick qualifies as best bet (VERY STRICT - absolute point gap)
        top_horse = sorted_horses[0]
        second_horse = sorted_horses[1]
        
        if top_horse.market_analysis:
            ma = top_horse.market_analysis
            point_gap = top_horse.score - second_horse.score
            
            is_best = False
            
            # EXCLUDE MAIDEN RACES - too unpredictable
            if race_class == "Maiden":
                is_best = False
            else:
                # Very short favourite (<=2.00) with 8+ point gap
                if ma.is_favourite and ma.average_odds <= 2.00 and point_gap >= 8:
                    is_best = True
                # Extreme short favourite (<=1.80) with 6+ point gap  
                elif ma.is_favourite and ma.average_odds <= 1.80 and point_gap >= 6:
                    is_best = True
                # Massive standout (10+ point gap) at reasonable odds
                elif point_gap >= 10 and ma.average_odds <= 4.0:
                    is_best = True
            
            # Store gap for display
            ma.gap_to_second = point_gap
                
            ma.is_best_bet = is_best
    
    def analyze_races(self, races: list) -> dict:
        """
        Analyze all races and return the best picks.
        """
        results = {
            'analysis_date': date.today().strftime('%Y-%m-%d'),
            'analysis_time': datetime.now().strftime('%H:%M:%S'),
            'total_races': len(races),
            'races': [],
            'top_picks': []
        }
        
        all_horses = []
        
        for race in races:
            if not race or not race.horses:
                continue
                
            race_analysis = {
                'track': race.track,
                'state': race.state,
                'race_number': race.race_number,
                'race_name': race.race_name,
                'race_class': race.race_class,
                'distance': race.distance,
                'race_time': race.race_time,
                'track_condition': race.track_condition,
                'runners': [],
                'market_analysis': None
            }
            
            # Calculate scores for all horses
            for horse in race.horses:
                horse.score = self.calculate_winning_chance(horse, race)
            
            # Calculate standout scores now that we have scores
            # Pass race_class to exclude maidens from best bets
            self._calculate_race_standouts(race.horses, race.race_class)
                
            # Sort by score
            sorted_horses = sorted(race.horses, key=lambda h: h.score, reverse=True)
            
            # Check if we have market data
            has_market_data = any(h.market_analysis for h in race.horses)
            
            for h in sorted_horses:
                runner_data = {
                    'number': h.number,
                    'name': h.name,
                    'barrier': h.barrier,
                    'jockey': h.jockey,
                    'trainer': h.trainer,
                    'odds': h.odds,
                    'last_5': h.last_5_runs,
                    'win_pct': round(h.win_percentage, 1),
                    'place_pct': round(h.place_percentage, 1),
                    'score': h.score,
                    'bookmaker_odds': [],
                    'market_analysis': None
                }
                
                # Add bookmaker odds if available
                if h.bookmaker_odds:
                    runner_data['bookmaker_odds'] = [
                        {'bookmaker': bo.bookmaker, 'win_odds': bo.win_odds, 'place_odds': bo.place_odds}
                        for bo in h.bookmaker_odds
                    ]
                    
                # Add market analysis if available
                if h.market_analysis:
                    ma = h.market_analysis
                    runner_data['market_analysis'] = {
                        'best_win_odds': ma.best_win_odds,
                        'best_win_bookmaker': ma.best_win_bookmaker,
                        'best_place_odds': ma.best_place_odds,
                        'best_place_bookmaker': ma.best_place_bookmaker,
                        'average_odds': ma.average_odds,
                        'odds_range': ma.odds_range,
                        'implied_probability': ma.implied_probability,
                        'is_favourite': ma.is_favourite,
                        'is_value_bet': ma.is_value_bet,
                        'is_best_bet': ma.is_best_bet,
                        'standout_score': ma.standout_score,
                        'race_rank': ma.race_rank,
                        'bookmaker_consensus': ma.bookmaker_consensus
                    }
                    
                race_analysis['runners'].append(runner_data)
                
                # Add to all horses for top picks
                all_horses.append({
                    'horse': h,
                    'race': race,
                    'race_key': f"{race.track} R{race.race_number}"
                })
            
            # Add market analysis summary for race
            if has_market_data:
                total_implied = sum(100/h.odds for h in race.horses if h.odds and h.odds > 0 and h.odds < 99)
                race_analysis['market_analysis'] = {
                    'overround': round(total_implied, 1),
                    'has_odds': True
                }
            
            # Add top 3 for this race
            if sorted_horses:
                race_analysis['top_3'] = []
                for h in sorted_horses[:3]:
                    top3_data = {
                        'number': h.number, 
                        'name': h.name, 
                        'score': h.score, 
                        'odds': h.odds
                    }
                    if h.market_analysis:
                        top3_data['market_analysis'] = {
                            'best_win_bookmaker': h.market_analysis.best_win_bookmaker,
                            'is_favourite': h.market_analysis.is_favourite,
                            'is_value_bet': h.market_analysis.is_value_bet,
                            'is_best_bet': h.market_analysis.is_best_bet,
                            'standout_score': h.market_analysis.standout_score,
                            'race_rank': h.market_analysis.race_rank,
                            'bookmaker_consensus': h.market_analysis.bookmaker_consensus,
                            'odds_range': h.market_analysis.odds_range
                        }
                    race_analysis['top_3'].append(top3_data)
            
            results['races'].append(race_analysis)
        
        # Get overall top picks - prioritize best bets first, then by score
        # Separate best bets from regular picks
        best_bets = []
        regular_picks = []
        
        for item in all_horses:
            h = item['horse']
            if h.market_analysis and h.market_analysis.is_best_bet:
                best_bets.append(item)
            else:
                regular_picks.append(item)
        
        # Sort best bets by score
        best_bets.sort(key=lambda x: x['horse'].score, reverse=True)
        regular_picks.sort(key=lambda x: x['horse'].score, reverse=True)
        
        # Combine: best bets first, then fill with top regular picks
        combined = best_bets + regular_picks
        
        for item in combined[:10]:
            h = item['horse']
            pick_data = {
                'race': item['race_key'],
                'number': h.number,
                'name': h.name,
                'odds': h.odds,
                'score': h.score,
                'form': h.last_5_runs
            }
            
            # Add market analysis if available
            if h.market_analysis:
                pick_data['market_analysis'] = {
                    'best_win_bookmaker': h.market_analysis.best_win_bookmaker,
                    'is_value_bet': h.market_analysis.is_value_bet,
                    'is_favourite': h.market_analysis.is_favourite,
                    'is_best_bet': h.market_analysis.is_best_bet,
                    'standout_score': h.market_analysis.standout_score,
                    'race_rank': h.market_analysis.race_rank
                }
                
            results['top_picks'].append(pick_data)
        
        # Store count of best bets for display
        results['best_bet_count'] = len(best_bets)
        
        return results
    
    def print_analysis(self, results: dict):
        """Print the analysis results in a formatted way."""
        print("\n" + "="*80)
        print(f"🏇 HORSE RACING FORM ANALYSIS - {results['analysis_date']}")
        print(f"   Analysis Time: {results['analysis_time']}")
        print("="*80)
        
        if not results['races']:
            print("\n⚠️  No races found for analysis today.")
            print("    This could mean:")
            print("    - No Australian meetings scheduled today")
            print("    - The website structure has changed")
            print("    - There's a connectivity issue")
            return
        
        # Check if we have market analysis data
        has_market_data = any(
            r.get('market_analysis') for r in results.get('races', [])
        )
        
        # First, show BEST BETS prominently (only the standout picks)
        best_bets = [p for p in results['top_picks'] if p.get('market_analysis', {}).get('is_best_bet')]
        
        if best_bets:
            # Show THE BEST BET OF THE DAY prominently
            top_bet = best_bets[0]
            odds_str = f"${top_bet['odds']:.2f}" if top_bet['odds'] < 99 else "N/A"
            market = top_bet.get('market_analysis', {})
            best_bookie = market.get('best_win_bookmaker', 'N/A')
            
            print("\n" + "="*80)
            print("   ***** BEST BET OF THE DAY *****")
            print("="*80)
            print(f"\n   >>> {top_bet['name'].upper()} <<<")
            print(f"   Race: {top_bet['race']}")
            print(f"   Best Odds: {odds_str} @ {best_bookie}")
            print(f"   Score: {top_bet['score']:.1f} points")
            print("="*80 + "\n")
            
            # Show other best bets if any
            if len(best_bets) > 1:
                print(f"Other Strong Picks ({len(best_bets)-1} more):")
                print("-"*60)
                for i, pick in enumerate(best_bets[1:], 2):
                    odds_str = f"${pick['odds']:.2f}" if pick['odds'] < 99 else "N/A"
                    market = pick.get('market_analysis', {})
                    best_bookie = market.get('best_win_bookmaker', 'N/A')
                    print(f"   #{i} {pick['name']} - {pick['race']} @ {odds_str}")
                print()
        else:
            print("\nNo standout best bets today - races look competitive")
            print("   Consider the top picks below, but exercise caution.")
        
        # Print top picks summary (all top 10)
        print(f"\n🏆 TOP 10 PICKS ACROSS ALL RACES")
        print("-"*80)
        
        if has_market_data:
            print(f"{'Rank':<5} {'Race':<20} {'Horse':<16} {'Odds':<10} {'Bookie':<12} {'Score':<7} {'Notes'}")
        else:
            print(f"{'Rank':<5} {'Race':<25} {'Horse':<20} {'Odds':<8} {'Score':<8} {'Form'}")
        print("-"*80)
        
        for i, pick in enumerate(results['top_picks'], 1):
            odds_str = f"${pick['odds']:.2f}" if pick['odds'] < 99 else "N/A"
            
            # Check for market analysis
            market = pick.get('market_analysis', {})
            if market:
                best_bookie = market.get('best_win_bookmaker', '')[:10]
                notes = []
                if market.get('is_best_bet'):
                    notes.append("🔥BEST")
                if market.get('is_favourite'):
                    notes.append("FAV")
                if market.get('is_value_bet'):
                    notes.append("VAL")
                notes_str = " ".join(notes)
                print(f"{i:<5} {pick['race']:<20} {pick['name'][:14]:<16} {odds_str:<10} {best_bookie:<12} {pick['score']:<7.1f} {notes_str}")
            else:
                print(f"{i:<5} {pick['race']:<25} {pick['name']:<20} {odds_str:<8} {pick['score']:<8.1f} {pick['form']}")
        
        # Print detailed race-by-race analysis
        print("\n" + "="*80)
        print("📊 DETAILED RACE-BY-RACE ANALYSIS")
        print("="*80)
        
        for race in results['races']:
            race_class = race.get('race_class', 'Open')
            class_display = f" [{race_class}]" if race_class else ""
            
            print(f"\n{'─'*80}")
            print(f"📍 {race['track']} ({race['state']}) - Race {race['race_number']}{class_display}")
            print(f"   {race['race_name']}")
            if race['distance']:
                print(f"   Distance: {race['distance']}m | Condition: {race['track_condition']} | Time: {race['race_time']}")
            
            # Print market summary if available
            if race.get('market_analysis'):
                market = race['market_analysis']
                print(f"   Market Overround: {market.get('overround', 'N/A')}%")
            
            print(f"{'─'*80}")
            
            if 'top_3' in race and race['top_3']:
                print(f"\n   🥇 TOP 3 SELECTIONS:")
                for i, h in enumerate(race['top_3'], 1):
                    medal = ['🥇', '🥈', '🥉'][i-1]
                    odds_str = f"${h['odds']:.2f}" if h['odds'] < 99 else "N/A"
                    
                    # Add market info if available
                    market = h.get('market_analysis', {})
                    if market:
                        consensus = market.get('bookmaker_consensus', '')
                        is_fav = "⭐FAV" if market.get('is_favourite', False) else ""
                        is_best = "�BEST BET" if market.get('is_best_bet', False) else ""
                        best_bookie = market.get('best_win_bookmaker', '')
                        print(f"   {medal} #{h['number']} {h['name']:<18} Score: {h['score']:.1f} | Best: {odds_str} @ {best_bookie} {is_fav} {is_best}")
                        if market.get('odds_range', 0) > 0.5:
                            print(f"       📊 Odds range: ${market.get('odds_range', 0):.2f} | Consensus: {consensus}")
                    else:
                        print(f"   {medal} #{h['number']} {h['name']:<20} Score: {h['score']:.1f} | Odds: {odds_str}")
            
            print(f"\n   Full Field (sorted by winning chance):")
            
            if race.get('market_analysis'):
                print(f"   {'#':<4} {'Horse':<18} {'Bar':<4} {'TAB':<8} {'SB':<8} {'Best':<10} {'Score':<6} {'Notes'}")
                print(f"   {'-'*80}")
                
                for r in race['runners'][:12]:
                    market = r.get('market_analysis', {})
                    tab_odds = "N/A"
                    sb_odds = "N/A"
                    best_odds = f"${r['odds']:.2f}" if r['odds'] < 99 else "N/A"
                    
                    # Extract bookmaker-specific odds
                    for bo in r.get('bookmaker_odds', []):
                        if bo.get('bookmaker') == 'TAB':
                            tab_odds = f"${bo.get('win_odds', 0):.2f}"
                        elif bo.get('bookmaker') == 'Sportsbet':
                            sb_odds = f"${bo.get('win_odds', 0):.2f}"
                    
                    notes = []
                    if market and market.get('is_best_bet'):
                        notes.append("🔥BEST")
                    elif market and market.get('is_favourite'):
                        notes.append("FAV")
                    notes_str = " ".join(notes)
                    
                    print(f"   {r['number']:<4} {r['name'][:16]:<18} {r['barrier']:<4} {tab_odds:<8} {sb_odds:<8} {best_odds:<10} {r['score']:<6.1f} {notes_str}")
            else:
                print(f"   {'#':<4} {'Horse':<20} {'Bar':<4} {'Odds':<8} {'Form':<10} {'Win%':<7} {'Score'}")
                print(f"   {'-'*70}")
                
                for r in race['runners'][:12]:
                    odds_str = f"${r['odds']:.2f}" if r['odds'] < 99 else "N/A"
                    print(f"   {r['number']:<4} {r['name'][:20]:<20} {r['barrier']:<4} {odds_str:<8} {r['last_5']:<10} {r['win_pct']:<7.1f} {r['score']:.1f}")
        
        # Print market analysis summary if available
        if has_market_data:
            print("\n" + "="*80)
            print("📈 SELECTION CRITERIA")
            print("-"*80)
            print("""
   🔥 BEST BET: Horse that stands out significantly from the rest of the field.
      - Must be #1 pick in the race with 15%+ score gap to 2nd place
      - Or favourite with strong market support and clear form edge
      - Longshots (>$15) excluded from best bet consideration
   
   ⭐ FAV: Market favourite (lowest average odds across bookmakers)
   � CONSENSUS: How closely bookmakers agree on this horse's odds
            """)
        
        print("\n" + "="*80)
        print("📝 ANALYSIS NOTES:")
        print("-"*80)
        print("""
   Score is calculated based on:
   • Recent form (last 5 runs) - 30 points max
   • Career win percentage - 20 points max  
   • Market odds (bookmaker confidence) - 25 points max
   • Barrier position - 10 points max
   • Track/distance history - 10 points max
   • Fitness (days since last run) - 5 points max
   
   💡 RUN WITH ODDS: python race.py --odds
      This enables live odds scraping from TAB & Sportsbet
   
   ⚠️  DISCLAIMER: This is for educational/entertainment purposes only.
   Gambling involves risk. Please gamble responsibly.
   For support: 1800 858 858 or gamblinghelponline.org.au
        """)
        print("="*80 + "\n")
    
    def run(self):
        """Main method to run the full analysis."""
        print("\n🏇 Punters.com.au Horse Racing Form Analyzer")
        print("   Analyzing Australian races for best winning chances...\n")
        
        # Check for odds scraper
        odds_scraper = getattr(self, 'odds_scraper', None)
        bookmaker_list = getattr(self, 'bookmaker_list', None)
        
        # Get today's meetings
        meetings = self.get_todays_meetings()
        
        if not meetings:
            print("\n❌ No Australian meetings found for today.")
            print("   Try running this script on a race day.")
            return None
        
        all_races = []
        
        # Process each meeting
        for meeting in meetings:
            print(f"\n📍 Processing {meeting['track']} ({meeting['state']})...")
            
            race_urls = self.get_race_urls(meeting)
            print(f"   Found {len(race_urls)} races")
            
            for race_info in race_urls:
                time.sleep(0.5)  # Be respectful to the server
                race = self.parse_race(race_info['url'], meeting)
                if race:
                    # Scrape bookmaker odds if enabled
                    if odds_scraper and bookmaker_list:
                        print(f"   📊 Fetching odds for Race {race.race_number}...")
                        try:
                            all_odds = odds_scraper.get_all_bookmaker_odds(
                                meeting['track'], 
                                race.race_number, 
                                meeting['date'],
                                bookmaker_list
                            )
                            
                            # Match odds to horses
                            for horse in race.horses:
                                horse_key = horse.name.lower()
                                if horse_key in all_odds:
                                    horse.bookmaker_odds = all_odds[horse_key]
                                    
                            # Run market analysis
                            odds_scraper.analyze_market(race.horses)
                            
                        except Exception as e:
                            print(f"      ⚠️  Odds scraping failed: {e}")
                    
                    all_races.append(race)
                    print(f"   ✓ Race {race.race_number}: {len(race.horses)} runners")
        
        if not all_races:
            print("\n❌ Could not parse any race data.")
            print("   The website structure may have changed.")
            return None
        
        # Analyze all races
        print(f"\n📊 Analyzing {len(all_races)} races...")
        results = self.analyze_races(all_races)
        
        # Print results
        self.print_analysis(results)
        
        # Save to JSON file
        output_file = f"racing_analysis_{date.today().strftime('%Y%m%d')}.json"
        with open(output_file, 'w') as f:
            json.dump(results, f, indent=2, default=str)
        print(f"📁 Full analysis saved to: {output_file}")
        
        return results


def main():
    """Entry point for the script."""
    import sys
    import argparse
    
    parser = argparse.ArgumentParser(description='Horse Racing Form Analyzer with Multi-Bookmaker Odds')
    parser.add_argument('date', nargs='?', help='Date in YYYYMMDD or YYYY-MM-DD format (default: today)')
    parser.add_argument('--odds', '-o', action='store_true', 
                        help='Scrape live odds from bookmakers (requires Selenium)')
    parser.add_argument('--bookmakers', '-b', type=str, default='tab,sportsbet',
                        help='Comma-separated list of bookmakers: tab,sportsbet (default: tab,sportsbet)')
    
    args = parser.parse_args()
    
    target_date = None
    if args.date:
        if re.match(r'^\d{8}$', args.date):
            target_date = args.date
        elif re.match(r'^\d{4}-\d{2}-\d{2}$', args.date):
            target_date = args.date.replace('-', '')
        else:
            print(f"Invalid date format. Use YYYYMMDD or YYYY-MM-DD")
            sys.exit(1)
    
    # Initialize bookmaker scraper if requested
    odds_scraper = None
    if args.odds:
        if not SELENIUM_AVAILABLE:
            print("\n⚠️  Selenium not installed. Install with:")
            print("   pip install selenium webdriver-manager")
            print("\nContinuing without live odds...\n")
        else:
            odds_scraper = BookmakerOddsScraper(headless=True)
            print("\n🎲 Bookmaker odds scraping enabled")
            print(f"   Bookmakers: {args.bookmakers.upper()}")
    
    analyzer = PuntersFormAnalyzer(target_date=target_date)
    analyzer.odds_scraper = odds_scraper
    analyzer.bookmaker_list = args.bookmakers.split(',') if args.odds else None
    
    try:
        analyzer.run()
    finally:
        if odds_scraper:
            odds_scraper.close()


if __name__ == "__main__":
    main()
