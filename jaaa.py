import asyncio
import json
import os
import shutil
import tempfile
import time
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import List, Dict, Any

import aiohttp
import telebot
from telebot.async_telebot import AsyncTeleBot
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from pyrogram import Client
from pyrogram.types import InputMediaDocument

# Configuration
BOT_TOKEN = '7585091660:AAFzAniwfIITE-1Ny7cA9OnREjny6KZIUPE'
API_ID = '27039491'
API_HASH = '92263c3738664146fc06e169f2e621e9'

# Global temp directory variable - make it visible
TEMP_DIR = "temp_files"

# Initialize bots
bot = AsyncTeleBot(BOT_TOKEN)
app = Client("pdf_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)

# Ensure temp directory exists
def ensure_temp_dir():
    """Ensure temp directory exists and is writable"""
    global TEMP_DIR
    try:
        os.makedirs(TEMP_DIR, exist_ok=True)
        # Test write permissions
        test_file = os.path.join(TEMP_DIR, "test_write.tmp")
        with open(test_file, 'w') as f:
            f.write("test")
        os.remove(test_file)
        print(f"✅ Temp directory '{TEMP_DIR}' ready")
    except Exception as e:
        print(f"❌ Error setting up temp directory: {e}")
        # Create fallback directory in root
        TEMP_DIR = "fallback_temp"
        os.makedirs(TEMP_DIR, exist_ok=True)
        print(f"✅ Using fallback temp directory: {TEMP_DIR}")

# Initialize temp directory
ensure_temp_dir()

class UnifiedProgressTracker:
    def __init__(self, total_images: int, video_name: str, user_name: str):
        self.total_images = total_images
        self.video_name = video_name
        self.user_name = user_name
        self.start_time = time.time()

        # Progress stages and their weights (totaling 100%)
        self.stages = {
            'downloading': 70,  # 70% of total progress
            'creating_index': 10,  # 10% of total progress
            'merging_pdf': 10,   # 10% of total progress
            'uploading': 10      # 10% of total progress
        }

        # Current progress tracking
        self.current_stage = 'downloading'
        self.stage_progress = 0.0  # 0-100 within current stage
        self.downloaded_images = 0
        self.upload_progress = 0.0
        # Upload specific tracking
        self.last_upload_bytes = 0
        self.last_upload_time = time.time()
        
        # Initialize speed tracking properly
        self.last_update_time = time.time()
        self.last_bytes = 0


        # Speed and transfer tracking for all stages
        self.stage_start_time = time.time()
        self.bytes_transferred = 0
        self.total_bytes = 0
        self.last_update_time = time.time()
        self.last_bytes = 0
        self.speed_history = []  # For smoothing speed calculations

        # Download specific tracking
        self.downloaded_bytes = 0
        self.total_download_bytes = 0
        self.download_speed_history = []

    def get_overall_progress(self) -> float:
        """Calculate overall progress (0-100)"""
        completed_stages_progress = 0

        # Add progress from completed stages
        for stage, weight in self.stages.items():
            if stage == self.current_stage:
                break
            completed_stages_progress += weight

        # Add progress from current stage
        current_stage_weight = self.stages[self.current_stage]
        current_stage_contribution = (self.stage_progress / 100) * current_stage_weight

        return completed_stages_progress + current_stage_contribution

    def update_download_progress(self, completed_images: int, bytes_downloaded: int = 0):
        """Update download progress with speed tracking"""
        current_time = time.time()
        self.current_stage = 'downloading'
        self.downloaded_images = completed_images
        self.stage_progress = (completed_images / self.total_images) * 100 if self.total_images > 0 else 100

        # Update download bytes and calculate speed
        if bytes_downloaded > 0:
            self.downloaded_bytes += bytes_downloaded

            # Calculate download speed
            time_diff = current_time - self.last_update_time
            if time_diff > 0 and self.last_update_time > 0:
                speed = bytes_downloaded / time_diff
                self.download_speed_history.append(speed)
                if len(self.download_speed_history) > 10:
                    self.download_speed_history.pop(0)

            self.last_update_time = current_time

    def set_stage(self, stage: str, progress: float = 0.0):
        """Set current stage and its progress"""
        if stage in self.stages:
            self.current_stage = stage
            self.stage_progress = progress
            self.stage_start_time = time.time()

            # Reset specific tracking for new stage
            if stage == 'uploading':
                self.bytes_transferred = 0
                self.total_bytes = 0
                self.speed_history = []
                self.last_update_time = time.time()
                self.last_bytes = 0
                self.last_upload_bytes = 0 # Reset upload specific tracking
                self.last_upload_time = time.time() # Reset upload specific tracking
            elif stage == 'merging_pdf':
                # Reset for merge tracking
                self.last_update_time = time.time()

    def get_current_speed(self) -> float:
        """Get current transfer speed in bytes per second"""
        if self.current_stage == 'downloading' and self.download_speed_history:
            return sum(self.download_speed_history) / len(self.download_speed_history)
        elif self.speed_history:
            return sum(self.speed_history) / len(self.speed_history)
        return 0.0

    def get_eta_seconds(self) -> float:
        """Calculate ETA in seconds"""
        if self.current_stage == 'downloading':
            if self.total_images > 0 and self.downloaded_images < self.total_images:
                avg_time_per_image = (time.time() - self.start_time) / max(self.downloaded_images, 1)
                remaining_images = self.total_images - self.downloaded_images
                return remaining_images * avg_time_per_image
        elif self.current_stage == 'uploading' and self.total_bytes > 0:
            remaining_bytes = self.total_bytes - self.bytes_transferred
            speed = self.get_current_speed()
            if speed > 0:
                return remaining_bytes / speed
        elif self.current_stage in ['creating_index', 'merging_pdf']:
            # Estimate based on stage progress
            if self.stage_progress > 0:
                elapsed = time.time() - self.stage_start_time
                progress_ratio = self.stage_progress / 100
                total_estimated = elapsed / progress_ratio if progress_ratio > 0 else elapsed
                return max(0, total_estimated - elapsed)
        return 0.0

    def format_bytes(self, bytes_count: int) -> str:
        """Format bytes in human readable format"""
        if bytes_count == 0:
            return "0.00B"
        for unit in ['B', 'KB', 'MB', 'GB']:
            if bytes_count < 1024:
                return f"{bytes_count:.2f}{unit}"
            bytes_count /= 1024
        return f"{bytes_count:.2f}TB"

    def format_speed(self, bytes_per_second: float) -> str:
        """Format speed in human readable format"""
        return f"{self.format_bytes(bytes_per_second)}/s"

    def update_upload_progress(self, progress: float, current_bytes: int = 0, total_bytes: int = 0):
        """Update upload progress with bytes information"""
        self.current_stage = 'uploading'
        self.stage_progress = progress
        self.upload_progress = progress

        if total_bytes > 0:
            self.total_bytes = total_bytes
        if current_bytes > 0:
            self.bytes_transferred = current_bytes
            # Update speed tracking
            self.update_bytes_transferred(current_bytes)

    def set_total_bytes(self, total_bytes: int):
        """Set total bytes for current operation"""
        self.total_bytes = total_bytes

    def update_bytes_transferred(self, bytes_transferred: int):
        """Update bytes transferred and calculate speed"""
        current_time = time.time()
        self.bytes_transferred = bytes_transferred

        # Calculate speed (bytes per second)
        time_diff = current_time - self.last_upload_time
        if time_diff > 0:
            bytes_diff = bytes_transferred - self.last_upload_bytes
            current_speed = bytes_diff / time_diff

            # Add to speed history for smoothing (keep last 10 measurements)
            self.speed_history.append(current_speed)
            if len(self.speed_history) > 10:
                self.speed_history.pop(0)

        self.last_upload_time = current_time
        self.last_upload_bytes = bytes_transferred

    def get_progress_message(self) -> str:
        """Get unified progress message with speed and ETA"""
        overall_progress = self.get_overall_progress()
        spinner = ["⣷", "⣯", "⣟", "⡿", "⢿", "⣻", "⣽", "⣾"][int(time.time() * 8) % 8]

        # Create progress bar
        progress_bar = self._create_progress_bar(overall_progress, 100)

        # Stage-specific details with speed and ETA
        stage_detail = ""
        speed_info = ""

        if self.current_stage == 'downloading':
            stage_detail = f"📥 Downloading images ({self.downloaded_images}/{self.total_images})"
            current_speed = self.get_current_speed()
            eta_seconds = self.get_eta_seconds()
            if current_speed > 0:
                speed_info = f"\n⚡ {self.format_speed(current_speed)} | " \
                           f"⏱️ {self._format_time(int(time.time() - self.start_time))} | " \
                           f"⌛ {self._format_time(int(eta_seconds))}"
                if self.downloaded_bytes > 0:
                    speed_info += f"\n📦 {self.format_bytes(self.downloaded_bytes)}"

        elif self.current_stage == 'creating_index':
            stage_detail = "📋 Creating comprehensive index pages"
            eta_seconds = self.get_eta_seconds()
            speed_info = f"\n⏱️ {self._format_time(int(time.time() - self.start_time))} | " \
                       f"⌛ {self._format_time(int(eta_seconds))}"

        elif self.current_stage == 'merging_pdf':
            # Calculate current image being processed
            current_image = int((self.stage_progress / 100) * self.total_images)
            stage_detail = f"📄 Merging PDF with original quality [{current_image}/{self.total_images}]"
            eta_seconds = self.get_eta_seconds()
            speed_info = f"\n⏱️ {self._format_time(int(time.time() - self.start_time))} | " \
                       f"⌛ {self._format_time(int(eta_seconds))}"

        elif self.current_stage == 'uploading':
            stage_detail = "📤 Uploading to Telegram"

            # Add detailed upload information
            if self.total_bytes > 0:
                current_speed = self.get_current_speed()
                eta_seconds = self.get_eta_seconds()

                speed_info = f"\n⚡ {self.format_speed(current_speed)} | " \
                           f"⏱️ {self._format_time(int(time.time() - self.start_time))} | " \
                           f"⌛ {self._format_time(int(eta_seconds))}\n" \
                           f"📦 {self.format_bytes(self.bytes_transferred)}/{self.format_bytes(self.total_bytes)}"

        base_message = f"{spinner} {self.video_name}\n" \
                      f"{stage_detail}\n" \
                      f"{progress_bar} {overall_progress:.1f}%"

        if speed_info:
            base_message += speed_info
        else:
            elapsed_time = int(time.time() - self.start_time)
            base_message += f"\n⏱️ {self._format_time(elapsed_time)}"

        base_message += f"\n👤 {self.user_name}"

        return base_message

    def _create_progress_bar(self, current: float, total: float, length: int = 20) -> str:
        if total == 0:
            return "[" + "░" * length + "]"
        filled = int(length * current / total)
        return "[" + "█" * filled + "░" * (length - filled) + "]"

    def _format_time(self, seconds: int) -> str:
        if seconds < 60:
            return f"{seconds}s"
        elif seconds < 3600:
            return f"{seconds//60}m{seconds%60}s"
        else:
            return f"{seconds//3600}h{(seconds%3600)//60}m"

async def download_image(session: aiohttp.ClientSession, url: str, timeout: int = 30, max_retries: int = 3) -> tuple[bytes, int]:
    """Download image from URL with retry mechanism and return bytes + size"""
    for attempt in range(max_retries):
        try:
            # Add delay between requests to avoid rate limiting
            if attempt > 0:
                await asyncio.sleep(2 ** attempt)  # Exponential backoff

            async with session.get(url, timeout=aiohttp.ClientTimeout(total=timeout)) as response:
                if response.status == 200:
                    data = await response.read()
                    return data, len(data)
                elif response.status == 429:  # Rate limited
                    retry_after = int(response.headers.get('Retry-After', 5))
                    await asyncio.sleep(retry_after)
                    continue
                else:
                    raise Exception(f"Failed to download image: HTTP {response.status}")
        except asyncio.TimeoutError:
            if attempt == max_retries - 1:
                raise Exception("Download timeout after all retries")
            continue
        except Exception as e:
            if attempt == max_retries - 1:
                raise Exception(f"Download error: {str(e)}")
            continue

    raise Exception("Failed to download after all retries")

async def create_comprehensive_index(c, page_width, page_height, video_name, section_name, data_items, total_content_pages):
    """Create comprehensive multi-page index with proper topic/subtopic organization"""

    # Organize data by topic and subtopic with proper hierarchy
    topic_hierarchy = {}

    for i, item in enumerate(data_items):
        topic_name = item.get('topicName', 'Unknown Topic').strip()
        subtopic_name = item.get('subtopicName', item.get('videoName', 'Unknown Subtopic')).strip()
        video_name_item = item.get('videoName', subtopic_name).strip()

        if topic_name not in topic_hierarchy:
            topic_hierarchy[topic_name] = {}

        if subtopic_name not in topic_hierarchy[topic_name]:
            topic_hierarchy[topic_name][subtopic_name] = []

        topic_hierarchy[topic_name][subtopic_name].append({
            'video': video_name_item,
            'page': i + 1,  # Will be adjusted after we know index page count
            'order': item.get('orderBY', 0),
            'original_index': i
        })

    # Sort everything alphabetically and by order
    sorted_topics = dict(sorted(topic_hierarchy.items()))
    for topic in sorted_topics.values():
        sorted_subtopics = dict(sorted(topic.items()))
        for subtopic_items in sorted_subtopics.values():
            subtopic_items.sort(key=lambda x: (x['order'], x['original_index']))
        topic.clear()
        topic.update(sorted_subtopics)

    # Calculate comprehensive index pages needed
    lines_per_page = 35  # Conservative spacing for readability

    # Count all elements that will be displayed
    total_lines = 0
    total_lines += 8  # Header section (title, section, date, TOC header, etc.)
    total_lines += len(sorted_topics) * 3  # Topic headers with spacing

    for topic_name, subtopics in sorted_topics.items():
        total_lines += len(subtopics) * 2  # Subtopic headers with spacing
        for subtopic_name, items in subtopics.items():
            # Group videos by name to show ranges
            video_groups = {}
            for item in items:
                video = item['video']
                if video not in video_groups:
                    video_groups[video] = []
                video_groups[video].append(item['page'])
            total_lines += len(video_groups)  # Video entries

    total_lines += 10  # Extra spacing and summary
    index_pages_needed = max(2, (total_lines + lines_per_page - 1) // lines_per_page)

    # Now adjust all page numbers to account for index pages
    for topic_name, subtopics in sorted_topics.items():
        for subtopic_name, items in subtopics.items():
            for item in items:
                item['page'] += index_pages_needed

    current_index_page = 1
    y_position = page_height - 60

    # Professional Header Layout
    c.setFont("Helvetica-Bold", 32)
    c.drawCentredString(page_width/2, y_position, video_name.upper())
    y_position -= 60

    # Add decorative line
    c.setLineWidth(2)
    c.line(page_width/4, y_position, 3*page_width/4, y_position)
    y_position -= 40

    c.setFont("Helvetica-Bold", 20)
    c.drawCentredString(page_width/2, y_position, f"📖 {section_name}")
    y_position -= 35

    c.setFont("Helvetica", 14)
    c.drawCentredString(page_width/2, y_position, f"📄 {len(data_items)} Content Pages | 📋 {index_pages_needed} Index Pages")
    y_position -= 25

    c.setFont("Helvetica", 12)
    c.drawCentredString(page_width/2, y_position, f"Generated: {datetime.now().strftime('%B %d, %Y')}")
    y_position -= 60

    # Professional TOC header with border
    c.setFillColor(colors.lightgrey)
    c.rect(40, y_position-10, page_width-80, 40, fill=1, stroke=1)
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 24)
    c.drawCentredString(page_width/2, y_position+5, "📚 TABLE OF CONTENTS")
    y_position -= 60

    # Main content index
    for topic_name, subtopics in sorted_topics.items():
        # Check if we need a new page
        estimated_lines_needed = 3 + len(subtopics) * 2 + sum(len(items) for items in subtopics.values())
        if y_position < 120 or (y_position - estimated_lines_needed * 15) < 100:
            # Add page footer
            c.setFont("Helvetica", 9)
            c.drawCentredString(page_width/2, 30, f"Index Page {current_index_page} of {index_pages_needed}")
            c.showPage()
            current_index_page += 1
            y_position = page_height - 60

            # Continue header on new page
            c.setFont("Helvetica-Bold", 18)
            c.drawCentredString(page_width/2, y_position, "📚 TABLE OF CONTENTS (continued)")
            y_position -= 50

        # Topic header with enhanced formatting
        c.setFont("Helvetica-Bold", 14)
        c.setFillColor(colors.black)
        c.drawString(50, y_position, f"📚 {topic_name.upper()}")
        y_position -= 25

        for subtopic_name, items in subtopics.items():
            # Check if we need a new page for subtopic
            if y_position < 100:
                c.setFont("Helvetica", 9)
                c.drawCentredString(page_width/2, 30, f"Index Page {current_index_page} of {index_pages_needed}")
                c.showPage()
                current_index_page += 1
                y_position = page_height - 60

                c.setFont("Helvetica-Bold", 18)
                c.drawCentredString(page_width/2, y_position, "📚 TABLE OF CONTENTS (continued)")
                y_position -= 50

            # Subtopic header
            c.setFont("Helvetica-Bold", 12)
            c.setFillColor(colors.black)
            c.drawString(70, y_position, f"📖 {subtopic_name}")
            y_position -= 20

            # Group videos by name to show page ranges
            video_groups = {}
            for item in items:
                video = item['video']
                if video not in video_groups:
                    video_groups[video] = []
                video_groups[video].append(item['page'])

            # Add video entries with page ranges
            for video_name_entry, pages in video_groups.items():
                if y_position < 80:
                    c.setFont("Helvetica", 9)
                    c.drawCentredString(page_width/2, 30, f"Index Page {current_index_page} of {index_pages_needed}")
                    c.showPage()
                    current_index_page += 1
                    y_position = page_height - 60

                    c.setFont("Helvetica-Bold", 18)
                    c.drawCentredString(page_width/2, y_position, "📚 TABLE OF CONTENTS (continued)")
                    y_position -= 50

                # Format page range
                if len(pages) == 1:
                    page_ref = f"Page {pages[0]}"
                else:
                    page_ref = f"Pages {min(pages)}-{max(pages)}"

                # Truncate video name if too long but show more characters
                display_name = video_name_entry[:60] + "..." if len(video_name_entry) > 60 else video_name_entry

                # Calculate dots for alignment
                base_length = len(display_name) + len(page_ref)
                dots_needed = max(3, 75 - base_length)
                dots = "." * dots_needed

                c.setFont("Helvetica", 10)
                c.drawString(90, y_position, f"📄 {display_name}")
                c.drawString(90 + len(f"📄 {display_name}") * 6, y_position, dots)
                c.drawRightString(page_width - 50, y_position, page_ref)
                y_position -= 15

            y_position -= 10  # Extra space between subtopics

        y_position -= 15  # Extra space between topics

    # Final page footer with comprehensive summary
    c.setFont("Helvetica", 9)
    summary_text = f"📊 Summary: {len(sorted_topics)} Topics | " \
                  f"{sum(len(subtopics) for subtopics in sorted_topics.values())} Subtopics | " \
                  f"{total_content_pages} Content Pages"
    c.drawCentredString(page_width/2, 50, summary_text)
    c.drawCentredString(page_width/2, 30, f"Index Page {current_index_page} of {index_pages_needed}")
    c.showPage()

    return index_pages_needed

def create_pdf_from_images_sync(images_data: List[bytes], video_name: str, section_name: str, data_items: List[Dict[str, Any]], progress_tracker=None) -> bytes:
    """Create PDF from image data preserving original quality with comprehensive indexing - SYNCHRONOUS"""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    from reportlab.lib.utils import ImageReader
    import io
    import gc

    buffer = BytesIO()

    # Get dimensions from first image to use for index pages
    index_page_size = A4  # Default fallback
    if images_data:
        try:
            first_img_buffer = BytesIO(images_data[0])
            first_img = Image.open(first_img_buffer)
            img_width, img_height = first_img.size
            # Use same dimensions as content images for index
            index_page_size = (img_width, img_height)
            first_img.close()
            first_img_buffer.close()
        except:
            pass

    page_width, page_height = index_page_size

    # Create canvas with same size as content images
    c = canvas.Canvas(buffer, pagesize=index_page_size)

    try:
        # Update progress for index creation
        if progress_tracker:
            progress_tracker.set_stage('creating_index', 10)

        # Create comprehensive multi-page index (synchronous version)
        index_pages_count = 0
        try:
            # Organize data by topic and subtopic with proper hierarchy
            topic_hierarchy = {}

            for i, item in enumerate(data_items):
                topic_name = item.get('topicName', 'Unknown Topic').strip()
                subtopic_name = item.get('subtopicName', item.get('videoName', 'Unknown Subtopic')).strip()
                video_name_item = item.get('videoName', subtopic_name).strip()

                if topic_name not in topic_hierarchy:
                    topic_hierarchy[topic_name] = {}

                if subtopic_name not in topic_hierarchy[topic_name]:
                    topic_hierarchy[topic_name][subtopic_name] = []

                topic_hierarchy[topic_name][subtopic_name].append({
                    'video': video_name_item,
                    'page': i + 1,  # Will be adjusted after we know index page count
                    'order': item.get('orderBY', 0),
                    'original_index': i
                })

            # Calculate index pages needed
            lines_per_page = 35
            total_lines = 8 + len(topic_hierarchy) * 3

            for topic_name, subtopics in topic_hierarchy.items():
                total_lines += len(subtopics) * 2
                for subtopic_name, items in subtopics.items():
                    video_groups = {}
                    for item in items:
                        video = item['video']
                        if video not in video_groups:
                            video_groups[video] = []
                        video_groups[video].append(item['page'])
                    total_lines += len(video_groups)

            total_lines += 10
            index_pages_count = max(2, (total_lines + lines_per_page - 1) // lines_per_page)

            if progress_tracker:
                progress_tracker.set_stage('creating_index', 50)

            # Sort everything alphabetically and by order
            sorted_topics = dict(sorted(topic_hierarchy.items()))
            for topic in sorted_topics.values():
                sorted_subtopics = dict(sorted(topic.items()))
                for subtopic_items in sorted_subtopics.values():
                    subtopic_items.sort(key=lambda x: (x['order'], x['original_index']))
                topic.clear()
                topic.update(sorted_subtopics)

            # Adjust all page numbers to account for index pages
            for topic_name, subtopics in sorted_topics.items():
                for subtopic_name, items in subtopics.items():
                    for item in items:
                        item['page'] += index_pages_count

            # Create comprehensive index
            y_position = page_height - 60

            # Professional Header Layout
            c.setFont("Helvetica-Bold", 32)
            c.drawCentredString(page_width/2, y_position, video_name.upper())
            y_position -= 60

            # Add decorative line
            c.setLineWidth(2)
            c.line(page_width/4, y_position, 3*page_width/4, y_position)
            y_position -= 40

            c.setFont("Helvetica-Bold", 20)
            c.drawCentredString(page_width/2, y_position, f"📖 {section_name}")
            y_position -= 35

            c.setFont("Helvetica", 14)
            c.drawCentredString(page_width/2, y_position, f"📄 {len(images_data)} Content Pages | 📋 {index_pages_count} Index Pages")
            y_position -= 25

            c.setFont("Helvetica", 12)
            c.drawCentredString(page_width/2, y_position, f"Generated: {datetime.now().strftime('%B %d, %Y')}")
            y_position -= 60

            # Professional TOC header with border
            c.setFillColor(colors.lightgrey)
            c.rect(40, y_position-10, page_width-80, 40, fill=1, stroke=1)
            c.setFillColor(colors.black)
            c.setFont("Helvetica-Bold", 24)
            c.drawCentredString(page_width/2, y_position+5, "📚 TABLE OF CONTENTS")
            y_position -= 60

            # Add comprehensive topic/subtopic index
            for topic_name, subtopics in sorted_topics.items():
                # Check if we need a new page
                if y_position < 150:
                    # Add page footer
                    c.setFont("Helvetica", 12)
                    c.drawCentredString(page_width/2, 30, "Made with love by YourWish♥️")
                    c.showPage()
                    y_position = page_height - 60

                    # Continue header on new page
                    c.setFont("Helvetica-Bold", 18)
                    c.drawCentredString(page_width/2, y_position, "📚 TABLE OF CONTENTS (continued)")
                    y_position -= 50

                # Topic header
                c.setFont("Helvetica-Bold", 14)
                c.setFillColor(colors.black)
                c.drawString(50, y_position, f"📚 {topic_name.upper()}")
                y_position -= 25

                for subtopic_name, items in subtopics.items():
                    # Check page space for subtopic
                    if y_position < 120:
                        c.setFont("Helvetica", 12)
                        c.drawCentredString(page_width/2, 30, "Made with love by YourWish♥️")
                        c.showPage()
                        y_position = page_height - 60

                        c.setFont("Helvetica-Bold", 18)
                        c.drawCentredString(page_width/2, y_position, "📚 TABLE OF CONTENTS (continued)")
                        y_position -= 50

                    # Subtopic header
                    c.setFont("Helvetica-Bold", 12)
                    c.setFillColor(colors.black)
                    c.drawString(70, y_position, f"📖 {subtopic_name}")
                    y_position -= 20

                    # Group videos by name to show page ranges
                    video_groups = {}
                    for item in items:
                        video = item['video']
                        if video not in video_groups:
                            video_groups[video] = []
                        video_groups[video].append(item['page'])

                    # Add video entries with page ranges
                    for video_name_entry, pages in video_groups.items():
                        if y_position < 80:
                            c.setFont("Helvetica", 12)
                            c.drawCentredString(page_width/2, 30, "Made with love by YourWish♥️")
                            c.showPage()
                            y_position = page_height - 60

                            c.setFont("Helvetica-Bold", 18)
                            c.drawCentredString(page_width/2, y_position, "📚 TABLE OF CONTENTS (continued)")
                            y_position -= 50

                        # Format page range
                        if len(pages) == 1:
                            page_ref = f"Page {pages[0]}"
                        else:
                            page_ref = f"Pages {min(pages)}-{max(pages)}"

                        # Display video name with page reference
                        display_name = video_name_entry[:60] + "..." if len(video_name_entry) > 60 else video_name_entry

                        # Calculate dots for alignment
                        base_length = len(display_name) + len(page_ref)
                        dots_needed = max(3, 75 - base_length)
                        dots = "." * dots_needed

                        c.setFont("Helvetica", 10)
                        c.drawString(90, y_position, f"📄 {display_name}")
                        c.drawString(90 + len(f"📄 {display_name}") * 6, y_position, dots)
                        c.drawRightString(page_width - 50, y_position, page_ref)
                        y_position -= 15

                    y_position -= 10  # Extra space between subtopics
                y_position -= 15  # Extra space between topics

            # Final page footer
            c.setFont("Helvetica", 12)
            c.drawCentredString(page_width/2, 30, "Made with love by YourWish♥️")
            c.showPage()

            if progress_tracker:
                progress_tracker.set_stage('creating_index', 100)

        except Exception as e:
            print(f"❌ Error creating comprehensive index: {e}")
            index_pages_count = 1

        print(f"✅ Created {index_pages_count} index pages")

    except Exception as e:
        print(f"❌ Error creating index: {e}")
        index_pages_count = 1

    # Update progress for PDF merging
    if progress_tracker:
        progress_tracker.set_stage('merging_pdf', 0)

    print(f"🔄 Starting to merge {len(images_data)} images into PDF...")

    # Add images with ZERO compression and ORIGINAL dimensions preserved
    successful_images = 0
    failed_images = 0
    last_update_time = 0

    for i, img_data in enumerate(images_data):
        try:
            # Update progress every 4 seconds or on last image to prevent flood wait
            current_time = time.time()
            should_update = (current_time - last_update_time >= 4.0) or (i == len(images_data) - 1)

            if progress_tracker and should_update:
                merge_progress = (i / len(images_data)) * 100
                progress_tracker.set_stage('merging_pdf', merge_progress)
                print(f"🔄 Merging progress: {merge_progress:.1f}% ({i+1}/{len(images_data)})")
                last_update_time = current_time

            # Validate image data
            if not img_data or len(img_data) < 100:
                print(f"⚠️  Skipping image {i+1}: Invalid or empty data")
                failed_images += 1
                continue

            # Get original image dimensions with proper buffer management
            temp_img = None
            original_width = 0
            original_height = 0
            original_format = None

            try:
                # Create temporary buffer for dimension reading only
                temp_buffer = BytesIO(img_data)
                temp_img = Image.open(temp_buffer)
                original_width, original_height = temp_img.size
                original_format = temp_img.format

                # Validate image dimensions
                if original_width <= 0 or original_height <= 0:
                    raise ValueError(f"Invalid image dimensions: {original_width}x{original_height}")

                # Close temp image and buffer after getting dimensions
                temp_img.close()
                temp_buffer.close()
                temp_img = None
                temp_buffer = None

            except Exception as img_error:
                print(f"❌ Error reading image {i+1}: {img_error}")
                if temp_img:
                    temp_img.close()
                failed_images += 1
                continue

            # Use EXACT original dimensions - no DPI conversion, no scaling
            try:
                # Convert pixels to points using 1:1 ratio to preserve exact dimensions
                final_width_points = original_width  # Keep exact pixel dimensions as points
                final_height_points = original_height  # Keep exact pixel dimensions as points

                # Validate point dimensions
                if final_width_points <= 0 or final_height_points <= 0:
                    raise ValueError(f"Invalid PDF points: {final_width_points}x{final_height_points}")

                # Create a custom page size that matches EXACT image dimensions
                custom_page_size = (final_width_points, final_height_points)
                c.setPageSize(custom_page_size)

                # Create NEW buffer for PDF rendering (don't reuse closed buffer)
                pdf_img_buffer = BytesIO(img_data)

                # Use ImageReader with fresh buffer - ZERO compression, EXACT sizing
                img_reader = ImageReader(pdf_img_buffer)
                c.drawImage(img_reader, 0, 0, final_width_points, final_height_points, preserveAspectRatio=True, mask='auto')

                # Close the PDF buffer after use
                pdf_img_buffer.close()

                # Add new page if not the last image
                if i < len(images_data) - 1:
                    c.showPage()

                successful_images += 1
                print(f"✅ Added image {i+1}/{len(images_data)} - EXACT Original: {original_width}x{original_height}px → PDF: {int(final_width_points)}x{int(final_height_points)}pts (1:1 ratio)")

            except Exception as pdf_error:
                print(f"❌ Error adding image {i+1} to PDF: {pdf_error}")
                failed_images += 1
                # Add error page with standard size
                try:
                    c.setPageSize(A4)
                    c.setFont("Helvetica", 12)
                    c.drawCentredString(page_width/2, page_height/2, f"Error loading image {i+1}")
                    c.setFont("Helvetica", 10)
                    c.drawCentredString(page_width/2, page_height/2 - 20, str(pdf_error)[:100])
                    if i < len(images_data) - 1:
                        c.showPage()
                except Exception as page_error:
                    print(f"❌ Error creating error page: {page_error}")

            # Force garbage collection every 10 images to manage memory
            if i % 10 == 0:
                gc.collect()

        except Exception as e:
            print(f"❌ Critical error processing image {i+1}: {e}")
            failed_images += 1
            # Try to continue with next image
            continue

    # Complete merge progress
    if progress_tracker:
        progress_tracker.set_stage('merging_pdf', 100)

    print(f"✅ PDF merging completed! Successful: {successful_images}, Failed: {failed_images}")

    try:
        c.save()
        pdf_data = buffer.getvalue()
        print(f"✅ PDF saved successfully, size: {len(pdf_data)} bytes")
        return pdf_data
    except Exception as save_error:
        print(f"❌ Error saving PDF: {save_error}")
        raise Exception(f"Failed to save PDF: {save_error}")
    finally:
        # Clean up
        buffer.close()
        gc.collect()

def get_user_temp_dir(user_id: int) -> str:
    """Get user-specific temporary directory in visible location"""
    # Create temp files directly in main temp folder for visibility
    temp_file_name = f"user_{user_id}_{int(time.time())}"
    user_dir = os.path.join(TEMP_DIR, temp_file_name)
    try:
        os.makedirs(user_dir, exist_ok=True)
        # Test write permissions
        test_file = os.path.join(user_dir, "test.tmp")
        with open(test_file, 'w') as f:
            f.write("test")
        os.remove(test_file)
        print(f"✅ User temp dir created: {user_dir}")
        return user_dir
    except Exception as e:
        print(f"Error creating user temp dir: {e}")
        # Use system temp as fallback
        fallback_dir = tempfile.mkdtemp(prefix=f"user_{user_id}_")
        print(f"Using fallback temp dir: {fallback_dir}")
        return fallback_dir

def cleanup_user_temp(temp_dir: str):
    """Clean up specific temporary directory"""
    if os.path.exists(temp_dir):
        shutil.rmtree(temp_dir, ignore_errors=True)
        print(f"Cleaned up temp files: {temp_dir}")

async def safe_reply(message, text, parse_mode=None):
    """Safely reply to a message, handling potential errors."""
    try:
        await bot.reply_to(message, text, parse_mode=parse_mode)
    except Exception as e:
        print(f"Error sending message: {e}")
        # Fallback to sending a message without reply if reply fails
        try:
            await bot.send_message(message.chat.id, text, parse_mode=parse_mode)
        except Exception as send_e:
            print(f"Failed to send message even without reply: {send_e}")

@bot.message_handler(commands=['start'])
async def send_welcome(message):
    welcome_text = """
🤖 **PDF Notes Bot with Comprehensive Indexing**

Send me a JSON file with image URLs and I'll create a PDF with detailed topic/subtopic indexing!

**Commands:**
/help - Show this help message
/clean - Clean your temporary files
/temp - Show temp files location

**Format:** Send JSON with this structure:
```json
{
  "sectionName": "Section Name",
  "videoName": "Video Name",
  "data": [
    {
      "imageURL": "url1",
      "orderBY": 1,
      "topicName": "Main Topic",
      "subtopicName": "Subtopic",
      "videoName": "Video Name"
    }
  ]
}
```

Features:
• Multi-page comprehensive index with topics/subtopics
• Original image quality preservation (no compression)
• Page number references for easy navigation
• Full speed/ETA tracking for all phases
• Visible temp files in ./temp_files/
    """
    await safe_reply(message, welcome_text, parse_mode='Markdown')

@bot.message_handler(commands=['help'])
async def send_help(message):
    await send_welcome(message)

@bot.message_handler(commands=['temp'])
async def show_temp_location(message):
    temp_info = f"📁 **Temp Files Location:**\n`{os.path.abspath(TEMP_DIR)}/`\n\n"
    if os.path.exists(TEMP_DIR):
        files = os.listdir(TEMP_DIR)
        if files:
            temp_info += f"📂 Current files: {len(files)}\n"
            for f in files[:5]:  # Show first 5 files
                temp_info += f"• {f}\n"
            if len(files) > 5:
                temp_info += f"... and {len(files) - 5} more"
        else:
            temp_info += "📂 No files currently"
    else:
        temp_info += "❌ Temp directory not found"

    await safe_reply(message, temp_info, parse_mode='Markdown')

@bot.message_handler(commands=['clean'])
async def clean_temp_files(message):
    try:
        # Clean all temp files
        if os.path.exists(TEMP_DIR):
            shutil.rmtree(TEMP_DIR, ignore_errors=True)
            ensure_temp_dir()
        await safe_reply(message, "✅ All temporary files have been cleaned!")
    except Exception as e:
        await safe_reply(message, f"❌ Error cleaning files: {str(e)}")

@bot.message_handler(content_types=['document'])
async def handle_document(message):
    user_temp_dir = None
    try:
        # Check if it's a JSON file
        if not message.document.file_name.endswith('.json'):
            await safe_reply(message, "❌ Please send a JSON file!")
            return

        user_name = message.from_user.first_name or message.from_user.username or "User"

        # Download the JSON file
        file_info = await bot.get_file(message.document.file_id)
        downloaded_file = await bot.download_file(file_info.file_path)

        # Parse JSON
        try:
            json_data = json.loads(downloaded_file.decode('utf-8'))
        except json.JSONDecodeError:
            await safe_reply(message, "❌ Invalid JSON format!")
            return

        # Extract data
        if isinstance(json_data, list) and len(json_data) > 0:
            # Handle the format from your example (array of objects)
            first_item = json_data[0]
            section_name = first_item.get('sectionName', 'Unknown Section')
            data_items = first_item.get('data', [])
        else:
            # Handle direct object format
            section_name = json_data.get('sectionName', 'Unknown Section')
            data_items = json_data.get('data', [])

        if not data_items:
            await safe_reply(message, "❌ No image data found in JSON!")
            return

        # Get video name from first item or use section name
        video_name = data_items[0].get('videoName', section_name) if data_items else section_name

        # Sort by orderBY
        data_items.sort(key=lambda x: x.get('orderBY', 0))

        # Extract image URLs
        image_urls = [item.get('imageURL') for item in data_items if item.get('imageURL')]

        if not image_urls:
            await safe_reply(message, "❌ No valid image URLs found!")
            return

        # Initialize unified progress tracker
        progress = UnifiedProgressTracker(len(image_urls), video_name, user_name)

        # Send initial progress message
        progress_msg = await bot.reply_to(message, progress.get_progress_message())

        # Ensure user temp directory exists
        user_temp_dir = get_user_temp_dir(message.from_user.id)

        # Download images with unified progress tracking and speed measurement
        images_data = []
        connector = aiohttp.TCPConnector(limit=5, limit_per_host=2)

        async with aiohttp.ClientSession(connector=connector) as session:
            for i, url in enumerate(image_urls):
                try:
                    if i > 0:
                        await asyncio.sleep(0.3)

                    img_data, img_size = await download_image(session, url)
                    images_data.append(img_data)

                    # Update unified progress with speed tracking
                    progress.update_download_progress(i + 1, img_size)

                    # Update progress message every 2 images
                    if (i + 1) % 2 == 0 or i == len(image_urls) - 1:
                        await bot.edit_message_text(
                            progress.get_progress_message(),
                            message.chat.id,
                            progress_msg.message_id
                        )

                except Exception as e:
                    print(f"Failed to download image {i+1}: {e}")
                    continue

        if not images_data:
            await bot.edit_message_text("❌ Failed to download any images!", message.chat.id, progress_msg.message_id)
            return

        # Update progress to index creation
        progress.set_stage('creating_index', 0)
        await bot.edit_message_text(progress.get_progress_message(), message.chat.id, progress_msg.message_id)

        # Simulate comprehensive index creation progress
        for p in [20, 40, 60, 80, 100]:
            progress.set_stage('creating_index', p)
            await bot.edit_message_text(progress.get_progress_message(), message.chat.id, progress_msg.message_id)
            await asyncio.sleep(0.3)

        # Update progress to PDF merging
        progress.set_stage('merging_pdf', 0)
        await bot.edit_message_text(progress.get_progress_message(), message.chat.id, progress_msg.message_id)

        # Create PDF with progress updates - USE SYNC VERSION to avoid crashes
        try:
            print(f"🔄 Starting PDF creation with {len(images_data)} images...")
            pdf_data = create_pdf_from_images_sync(images_data, video_name, section_name, data_items, progress)

            if not pdf_data or len(pdf_data) < 1000:
                raise Exception("PDF creation resulted in empty or invalid file")

            print(f"✅ PDF creation completed successfully, size: {len(pdf_data)} bytes")

        except Exception as e:
            error_msg = f"PDF creation failed: {str(e)}"
            print(f"❌ {error_msg}")
            await bot.edit_message_text(f"❌ {error_msg}\n\nPlease try again or contact support if the issue persists.", message.chat.id, progress_msg.message_id)
            return

        # Complete merging stage
        progress.set_stage('merging_pdf', 100)
        await bot.edit_message_text(progress.get_progress_message(), message.chat.id, progress_msg.message_id)

        # Save PDF to temp file - use JSON filename
        json_filename = message.document.file_name.replace('.json', '')
        pdf_filename = f"{json_filename}.pdf"
        pdf_path = os.path.join(user_temp_dir, pdf_filename)

        with open(pdf_path, 'wb') as f:
            f.write(pdf_data)

        file_size = len(pdf_data)
        file_size_mb = file_size / (1024 * 1024)

        print(f"✅ PDF saved to: {pdf_path} ({file_size_mb:.1f} MB)")

        # Upload PDF with unified progress
        try:
            progress.set_stage('uploading', 0)
            progress.set_total_bytes(file_size)
            await bot.edit_message_text(progress.get_progress_message(), message.chat.id, progress_msg.message_id)

            # Try telebot first for smaller files (< 50MB)
            if file_size < 50 * 1024 * 1024:
                # Simulate upload progress for telebot with byte tracking
                progress_steps = [10, 25, 45, 65, 80, 90, 95, 98, 100]
                for i, p in enumerate(progress_steps):
                    current_bytes = int((p / 100) * file_size)
                    progress.update_upload_progress(p, current_bytes, file_size)
                    await bot.edit_message_text(progress.get_progress_message(), message.chat.id, progress_msg.message_id)
                    await asyncio.sleep(0.4)

                with open(pdf_path, 'rb') as doc:
                    await bot.send_document(
                        message.chat.id,
                        doc,
                        caption=f"📚 **{video_name}**\n🏷️ Section: {section_name}\n📄 Pages: Multi-page index + {len(images_data)} content\n💾 Size: {file_size_mb:.1f} MB (Original Quality)",
                        parse_mode='Markdown'
                    )
            else:
                # Use Pyrogram for large files
                if not app.is_connected:
                    await app.start()

                def progress_callback(current, total):
                    percent = (current / total) * 100
                    progress.update_upload_progress(percent, current, total)
                    # Update progress message every 5% to avoid rate limiting
                    if int(percent) % 5 == 0 or percent >= 99:
                        try:
                            asyncio.create_task(bot.edit_message_text(
                                progress.get_progress_message(),
                                message.chat.id,
                                progress_msg.message_id
                            ))
                        except:
                            pass

                await app.send_document(
                    message.chat.id,
                    pdf_path,
                    caption=f"📚 **{video_name}**\n🏷️ Section: {section_name}\n📄 Pages: Multi-page index + {len(images_data)} content\n💾 Size: {file_size_mb:.1f} MB (Original Quality)",
                    progress=progress_callback
                )

                if app.is_connected:
                    await app.stop()

            # Delete progress message and send completion
            try:
                await bot.delete_message(message.chat.id, progress_msg.message_id)
            except:
                pass

            await bot.send_message(
                message.chat.id,
                f"✅ **PDF Created Successfully!**\n\n"
                f"📚 **{video_name}**\n"
                f"🏷️ Section: {section_name}\n"
                f"📄 Total Pages: Multi-page comprehensive index + {len(images_data)} content pages\n"
                f"💾 File Size: {file_size_mb:.1f} MB (Original Quality Preserved)\n"
                f"⏱️ Processing Time: {progress._format_time(int(time.time() - progress.start_time))}\n\n"
                f"✨ Features: Complete topic/subtopic indexing, original image quality, page references\n"
                f"📁 Temp files saved in: `{user_temp_dir}`\n\n"
                f"Use /clean to remove temporary files or /temp to see temp location.",
                parse_mode='Markdown'
            )

        except Exception as e:
            print(f"Upload error: {e}")
            try:
                await bot.edit_message_text(f"❌ Upload failed: {str(e)}", message.chat.id, progress_msg.message_id)
            except:
                await bot.send_message(message.chat.id, f"❌ Upload failed: {str(e)}")

    except Exception as e:
        print(f"Error processing document: {e}")
        await safe_reply(message, f"❌ Error processing document: {str(e)}")

@bot.message_handler(func=lambda message: True)
async def handle_text(message):
    await safe_reply(message, "Please send a JSON file with image URLs. Use /help for more information.")

async def main():
    print("🤖 Bot starting...")
    ensure_temp_dir()  # Double-check temp directory
    await bot.polling(non_stop=True)

if __name__ == '__main__':
    asyncio.run(main())