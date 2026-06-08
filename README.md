# YouTube Language Localizer

## Overview

YouTube Language Localizer is a multilingual educational video discovery and caption localization platform. The application searches YouTube for educational content, identifies the most relevant videos, retrieves available subtitles, and automatically translates captions into the user's preferred language.

When subtitles are not available, the system falls back to speech recognition using Vosk to generate captions directly from the video's audio.

The platform improves accessibility and enables users to consume educational content across language barriers.

--- 

## Features

### Educational Video Discovery

- Search educational videos by topic
- Filters non-educational content
- Selects videos using engagement and relevance metrics
- Supports English and Hindi educational content

### Intelligent Video Ranking

- View count analysis
- Engagement-based ranking
- Educational keyword detection
- Educational channel prioritization

### Multi-Stage Caption Pipeline

The application attempts caption generation using:

1. Native YouTube captions
2. Downloaded subtitle tracks using yt-dlp
3. Local speech recognition using Vosk

### Speech Recognition

- Offline speech-to-text transcription
- English Vosk model support
- Hindi Vosk model support
- Automatic language detection

### Multilingual Translation

- English to Hindi translation
- Hindi to English translation
- Automatic caption localization
- Batch translation processing

### Interactive Video Experience

- Embedded YouTube playback
- Synchronized subtitles
- Dynamic language switching
- Real-time caption display

## Technology Stack

### Backend

- Python
- FastAPI
- HTTPX

### APIs

- YouTube Data API
- YouTube Transcript API

### AI and NLP

- Vosk Speech Recognition
- Language Detection
- Automated Translation

### Media Processing

- yt-dlp
- FFmpeg

### Frontend

- HTML
- CSS
- JavaScript

## System Workflow

User Topic Query
↓
YouTube Search
↓
Educational Video Ranking
↓
Best Video Selection
↓
Caption Retrieval
↓
Translation or Speech Recognition
↓
Subtitle Localization
↓
Video Playback

## Applications

- Educational Content Accessibility
- E-Learning Platforms
- Multilingual Learning
- Language Learning Assistance
- Digital Education Systems
- Knowledge Localization

## Future Improvements

- Additional Indian language support
- AI-generated video summaries
- Playlist localization
- Personalized recommendations
- Downloadable subtitle files
- Learning analytics dashboard