from fastapi import FastAPI
from dotenv import load_dotenv
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from contextlib import asynccontextmanager
import os
import requests
import time
import traceback
import json

import firebase_admin
from firebase_admin import credentials, firestore

from google import genai

load_dotenv()

MARKETAUX_API_KEY = os.getenv("MARKETAUX_API_KEY")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

IST = ZoneInfo("Asia/Kolkata")

#Firebase
firebase_service_account = json.loads(
    os.getenv("FIREBASE_SERVICE_ACCOUNT")
)

cred = credentials.Certificate(firebase_service_account)
firebase_admin.initialize_app(cred)

db = firestore.client()

#gemini
client = genai.Client(api_key=GEMINI_API_KEY)

def fetch_news(search_query, page_no):
    url = "https://api.marketaux.com/v1/news/all"

    params = {
        "api_token": MARKETAUX_API_KEY,
        "search": search_query,
        "language": "en",
        "countries": "in",
        "group_similar":"true",
        "sort": "relevance_score",
        "published_on": datetime.now(IST).strftime("%Y-%m-%d"),
        "page":page_no,
    }

    response = requests.get(url,params=params)
    response.raise_for_status()

    data = response.json()

    return data.get("data",[])


def clean_news(articles):
    cleaned_articles = []

    for article in articles:
        cleaned_articles.append({
            "title": article.get("title"),
            "description": article.get("description")
        })
    return cleaned_articles


def create_summary(market_news, catalyst_news, stock_news):

    prompt = f"""
You are an Indian stock market analyst.

Using the news below, create a clear summary of today's Indian stock market.
Don't make bullets. Give a paragraph.
Don't generate any values yourself.

MARKET NEWS:
{market_news}

MARKET CATALYST NEWS:
{catalyst_news}

STOCK-SPECIFIC NEWS:
{stock_news}

Give the response in this format:

A short overall summary.
Explain the main reasons of the move.
Mention important companies and why they moved.


"""

    response = client.models.generate_content(
        model="gemini-3.6-flash",
        contents=prompt
    )

    return response.text


def delete_old_summaries():
    cutoff_date = (
        datetime.now(timezone.utc) - timedelta(days=7)
    )

    old_docs = (
        db.collection("market_summaries").where("created_at","<",cutoff_date).stream()
    )

    for document in old_docs:
        document.reference.delete()


def generate_daily_summary():
    #Fetch articles
    market_news = []
    
    market_query = (
    '("Nifty" | "Sensex" | "Indian stock market" | "Indian equities") '
    '+ '
    '(rally | surge | gain | rise | fall | drop | decline | correction)'
    )
    
    for page in range(1,4):
        articles = fetch_news(market_query,page)
        market_news.extend(articles)
    
    catalyst_news = []
    
    catalyst_query = (
    '("Nifty" | "Sensex" | "Indian stock market") '
    '+ '
    '('
    'RBI | inflation | "interest rates" | FII | "foreign investors" '
    '| DII | crude | oil | rupee | dollar '
    '| tariff* | "trade deal" | "Federal Reserve" | geopolitics'
    ')'
    )
    
    for page in range(1,4):
        articles = fetch_news(catalyst_query,page)
        catalyst_news.extend(articles)
    
    stock_news = []
    
    stock_query = (
    '(shares | stock | stocks) '
    '+ '
    '('
    'rally | surge | jump | gain | soar '
    '| fall | plunge | decline '
    '| results | earnings | profit | loss '
    '| order | contract | deal '
    '| acquisition | merger '
    '| dividend | bonus | buyback '
    '| upgrade | downgrade'
    ')'
    )
    
    for page in range(1,4):
        articles = fetch_news(stock_query,page)
        stock_news.extend(articles)
    

    #Clean the articles
    market_news = clean_news(market_news)
    catalyst_news = clean_news(catalyst_news)
    stock_news = clean_news(stock_news)

    #Create Gemini summary
    summary = create_summary(market_news,catalyst_news,stock_news)

    today = datetime.now(IST).strftime("%Y-%m-%d")

    #Saving to firestore
    db.collection("market_summaries").document(today).set({
        "date":today,
        "created_at": datetime.now(timezone.utc),
        "summary": summary
    })

    delete_old_summaries()

    return summary

def run_daily_summary_with_retry():
    max_attempts = 10

    for attempt in range(1,max_attempts+1):
        try:
            summary = generate_daily_summary()
            return summary
        except Exception as e:
            traceback.print_exc()

            if attempt < max_attempts:
                time.sleep(60)
    
scheduler = BackgroundScheduler(timezone=IST)
scheduler.add_job(
    run_daily_summary_with_retry,
    CronTrigger(
        day_of_week="mon-fri",
        hour=15,
        minute=40,
        timezone=IST
    ),
    id="daily_market_summary",
    replace_existing=True 
)

@asynccontextmanager
async def lifespan(app: FastAPI):
    scheduler.start()
    yield
    scheduler.shutdown()

app = FastAPI(lifespan=lifespan)


@app.get("/")
def home():
    return {
        "message": "Market Summary API is running"
    }

@app.post("/generate-summary")
def generate_summary():
    summary = generate_daily_summary()
    return {
        "message" : "Summary generated successfully",
        "summary": summary
    }



