# AI-Driven Product Assistant

An AI-powered Product Management Copilot that turns customer feedback into structured product insights and helps teams move from understanding customer problems to planning product work.

The application brings feedback management, AI-assisted analysis, feature prioritization, PRD and user-story generation, roadmap recommendations, and product conversations into one workspace.

---

## Table of Contents

- [Overview](#overview)
- [What the Application Does](#what-the-application-does)
- [AI Analysis Pipeline](#ai-analysis-pipeline)
- [Architecture](#architecture)
- [Technology Stack](#technology-stack)
- [Repository Structure](#repository-structure)
- [Getting Started](#getting-started)
  - [Prerequisites](#prerequisites)
  - [1. Clone the Repository](#1-clone-the-repository)
  - [2. Configure MongoDB and the Main Backend](#2-configure-mongodb-and-the-main-backend)
  - [3. Configure the AI Module](#3-configure-the-ai-module)
  - [4. Configure the Frontend](#4-configure-the-frontend)
  - [5. Start the Services](#5-start-the-services)
- [Application URLs](#application-urls)
- [API Overview](#api-overview)
- [Sample Feedback Data](#sample-feedback-data)
- [Running Tests](#running-tests)
- [Configuration and Security Notes](#configuration-and-security-notes)

---

## Overview

Product teams receive feedback through different channels: in-app submissions, customer reviews, support tickets, and other communication. This information is often unstructured and spread across multiple sources. Manually reviewing it makes it difficult to identify recurring issues, understand changing customer needs, and turn feedback into a prioritized product plan.

The AI-Driven Product Assistant addresses this problem with a centralized workspace and a multi-agent AI workflow. It analyzes feedback, identifies themes and pain points, groups related feature requests, examines trends over time, and uses the resulting insights to support product prioritization and planning.

## What the Application Does

### Customer feedback and workspaces

- Import and manage customer feedback datasets.
- Work with feedback associated with user workspaces.
- Review feedback themes and analysis results.
- Keep analysis runs available for later review.

### AI-powered feedback intelligence

- Extract recurring themes from unstructured feedback.
- Identify customer pain points and the problems behind them.
- Group related feature requests into feature clusters.
- Analyze recurring and emerging topics over time.
- Preserve links between AI-generated insights and their supporting feedback records.

### Product planning support

- Generate feature candidates from identified feature clusters.
- Prioritize candidates using a structured scoring workflow.
- Generate Product Requirement Documents (PRDs).
- Generate user stories and acceptance criteria.
- Produce roadmap recommendations and milestone-oriented strategy outputs.
- Generate executive summaries from product analysis results.

### Product Assistant chat

The conversational Product Assistant can answer product-related questions using the available product context and analysis outputs. Specialist workflows are available for PRD generation, user-story generation, and feature prioritization.

### Application management

The application also includes dashboard and workspace functionality, role-aware access, user administration, preferences, and notifications for relevant application events.

---

## AI Analysis Pipeline

The feedback-analysis stage uses four specialized CrewAI agents. They run sequentially so downstream agents can use structured context from earlier stages.

| Agent | Responsibility | Main output |
|---|---|---|
| **Agent 1 — Theme Extraction** | Finds common topics and patterns across feedback records. | Themes and supporting feedback references |
| **Agent 2 — Pain-Point Identification** | Identifies customer problems, friction, and recurring complaints. | Pain points and supporting evidence |
| **Agent 3 — Feature Request Clustering** | Groups related feature requests and product opportunities. | Feature clusters and their supporting feedback |
| **Agent 4 — Trend Analysis** | Examines how themes, pain points, and feature clusters change over time. | Trend direction, weekly activity, recurring topics, and emerging topics |

### Evidence and trend calculations

Agent 4 receives compact references to upstream context rather than being asked to invent or reproduce original feedback IDs. The service resolves those references back to the original feedback records. Weekly counts, total mentions, and trend-direction metadata are calculated in Python from the original timestamps. This keeps record attribution and time-based calculations deterministic while the model focuses on interpreting the trend.

### Complete Product Analysis workflow

The complete workflow extends the four-agent feedback analysis into a broader product-planning process:

1. **Feedback analysis** — execute the four agents, using batches for larger datasets.
2. **Feature candidate generation** — convert feature-cluster outputs into validated feature candidates.
3. **Feature prioritization** — score and rank the candidates using the selected prioritization strategy and available context.
4. **Roadmap generation** — generate roadmap and milestone recommendations.
5. **Executive summary** — produce a concise summary of the analysis and product opportunities.

The workflow reports stage status and can return partial results when a downstream stage cannot complete. Feedback batches are processed with a configurable batch size. The current AI module defines a default batch size of 200 records and supports up to 10,000 records per analysis request.

---

## Architecture

The application is split into three primary runtime services:

```mermaid
flowchart TD
    U[User] --> FE[React + Vite Frontend\nPort 5173]
    FE --> API[FastAPI Main Backend\nPort 8000]
    API <--> DB[(MongoDB)]
    API --> AI[FastAPI AI Module\nPort 8001]
    AI --> CA[CrewAI Agents and AI Services]
    CA --> GM[Google Gemini API]
```

### Frontend

The React application provides the user interface for authentication, workspaces, feedback, dashboards, AI analysis, product planning, chat, and notifications. It communicates with the main backend through an Axios-based API client.

The frontend supports two API modes:

- `mock` — uses the local mock API implementation.
- `real` — sends requests to the configured FastAPI backend.

### Main backend

The main FastAPI service is responsible for application APIs, authentication and session handling, role-aware access, workspace and feedback operations, and MongoDB persistence. It also coordinates analysis requests and communicates with the AI module over HTTP.

### AI module

The AI module is a separate FastAPI service. It contains the Pydantic request/response schemas, CrewAI agents, orchestration services, batch processing, and complete product-analysis workflow. Gemini is configured as the LLM provider through environment settings.

### Data storage

The main backend uses MongoDB for application data, including feedback and saved analysis information. Configure either a local MongoDB instance or a MongoDB Atlas connection string.

---

## Technology Stack

| Layer | Technologies |
|---|---|
| Frontend | React 18, JavaScript, Vite 6, React Router |
| UI and charts | Tailwind CSS, Lucide React, Recharts |
| HTTP client | Axios |
| Main backend | Python, FastAPI, Pydantic, PyMongo |
| AI service | Python, FastAPI, CrewAI, Pydantic |
| LLM integration | Google Gemini through the Google Gen AI integration |
| Database | MongoDB / MongoDB Atlas |
| Service communication | REST APIs, HTTPX |
| Testing | Pytest |

---

## Repository Structure

```text
AI-Driven-Product-Assistant/
│
├── ai_module/
│   ├── app/
│   │   ├── core/              # AI provider and application settings
│   │   ├── schemas/           # Pydantic request and response models
│   │   ├── services/          # Agents, orchestration, and batch services
│   │   └── main.py            # AI module FastAPI application
│   ├── tests/                 # AI module tests
│   └── requirements.txt
│
├── backend/
│   ├── routes/                # Main application API routes
│   ├── services/              # Backend workflows and persistence services
│   ├── app.py                 # Main FastAPI application
│   ├── config.py              # Backend configuration
│   ├── db.py                  # MongoDB connection management
│   └── requirements.txt
│
├── database/                  # Database-related project files
├── datasets/                  # Sample customer feedback JSON datasets
├── public/                    # Static frontend assets
├── src/
│   ├── api/                   # API client and API configuration
│   ├── components/             # Reusable React components
│   └── pages/                  # Application pages
│
├── package.json
├── vite.config.js
└── README.md
```

---

## Getting Started

The application runs as three services: the AI module, the main backend, and the React frontend. MongoDB must also be available to the main backend.

### Prerequisites

- Python 3.10 or later (Python 3.11 or 3.12 recommended).
- Node.js 18 or later and npm.
- MongoDB running locally or a MongoDB Atlas connection string.
- A Google Gemini API key for AI-powered features.
- Git.

### 1. Clone the Repository

```bash
git clone https://github.com/Ayushikor/Infosys_Springboard_AI-Driven-Product-Assistant.git
cd Infosys_Springboard_AI-Driven-Product-Assistant
```

### 2. Configure MongoDB and the Main Backend

Make sure MongoDB is running, or prepare your MongoDB Atlas connection string.

Create `backend/.env`:

```env
MONGO_URI=mongodb://localhost:27017
MONGO_DB_NAME=product_assistant_db
SECRET_KEY=replace-with-a-long-random-secret
AI_SERVICE_URL=http://127.0.0.1:8001
AI_SERVICE_TIMEOUT_SECONDS=300
ENSURE_INDEXES=true
PORT=8000
DEBUG=0
```

For MongoDB Atlas, replace `MONGO_URI` with your Atlas connection string. Use a private, strong value for `SECRET_KEY`.

Install the backend dependencies:

```bash
cd backend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

On Windows PowerShell, activate the environment with:

```powershell
.venv\Scripts\Activate.ps1
```

Start the backend from the `backend` directory:

```bash
python -m uvicorn app:app --host 127.0.0.1 --port 8000 --reload
```

Keep this terminal running.

### 3. Configure the AI Module

Open a second terminal and move to the repository's `ai_module` directory:

```bash
cd ai_module
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Create `ai_module/.env`:

```env
GEMINI_API_KEY=your_gemini_api_key
GEMINI_MODEL=your_supported_gemini_model
```

`GEMINI_MODEL` selects the model configured for the AI agents. Use a model name supported by your Gemini API access. Do not commit the API key.

Start the AI module from the `ai_module` directory:

```bash
python -m uvicorn app.main:app --host 127.0.0.1 --port 8001 --reload
```

Keep this terminal running. The main backend uses `AI_SERVICE_URL` to reach this service.

### 4. Configure the Frontend

Open a third terminal at the repository root. Create a root-level `.env` file:

```env
VITE_API_MODE=real
VITE_API_BASE_URL=http://localhost:8000/api
```

Install the frontend dependencies:

```bash
npm install
```

The frontend API client defaults to mock mode when `VITE_API_MODE` is not set. Set it to `real` to connect to the backend.

### 5. Start the Services

With MongoDB and the two Python services running, start Vite from the repository root:

```bash
npm run dev
```

Open the local URL printed by Vite, normally `http://localhost:5173`.

For a production frontend build:

```bash
npm run build
```

---

## Application URLs

| Service | URL |
|---|---|
| React frontend | `http://localhost:5173` |
| Main backend | `http://127.0.0.1:8000` |
| Main backend health | `http://127.0.0.1:8000/api/health` |
| Main backend API docs | `http://127.0.0.1:8000/docs` |
| AI module health | `http://127.0.0.1:8001/health` |
| AI module API docs | `http://127.0.0.1:8001/docs` |

The AI module health endpoint checks that the service is responding. The main backend health endpoint also checks MongoDB connectivity.

---

## API Overview

The application exposes additional resource routes for authentication, users, workspaces, feedback, themes, features, PRDs, roadmaps, preferences, chat, and notifications. The following are the main analysis and AI endpoints.

### Main backend

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/health` | Check backend and MongoDB health |
| `POST` | `/api/analysis/run` | Run the four-agent feedback analysis pipeline |
| `POST` | `/api/analysis/complete` | Run complete product analysis, including prioritization and roadmap outputs |
| `GET` | `/api/analysis/runs` | List analysis history |
| `GET` | `/api/analysis/runs/latest` | Retrieve the latest analysis run |
| `GET` | `/api/analysis/runs/{run_id}` | Retrieve a saved analysis run |
| `GET` | `/api/analysis/runs/{run_id}/batches` | Retrieve batch details for an analysis run |

### AI module

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/health` | Check AI module availability |
| `POST` | `/themes/extract` | Run theme extraction |
| `POST` | `/pain-points/identify` | Identify customer pain points |
| `POST` | `/features/cluster` | Cluster feature requests |
| `POST` | `/trends/analyze` | Analyze feedback trends |
| `POST` | `/analysis/run-all` | Run the four-agent analysis pipeline |
| `POST` | `/analysis/aggregate-batches` | Deterministically aggregate completed batches |
| `POST` | `/analysis/complete` | Run the complete product-analysis workflow |
| `POST` | `/prd/generate` | Generate a PRD |
| `POST` | `/user-stories/generate` | Generate user stories and acceptance criteria |
| `POST` | `/features/prioritize` | Prioritize feature candidates |
| `POST` | `/roadmap/recommendations` | Generate roadmap recommendations |
| `POST` | `/strategy/executive-summary` | Generate an executive summary |
| `POST` | `/chat` | Send a request to the Product Assistant chat workflow |

The FastAPI Swagger interfaces at `/docs` provide request and response schemas for each service.

---

## Sample Feedback Data

The repository includes JSON datasets in `datasets/` for local analysis and development:

- `customer_feedback.json`
- `support_tickets.json`
- `user_reviews.json`

The dataset loader normalizes these sources into a common feedback structure. Each record is expected to include:

```json
{
  "feedback_id": "FB-001",
  "source_channel": "In-App Widget",
  "raw_text": "The CSV import freezes when a large file is uploaded.",
  "timestamp": "2026-01-15T10:30:00Z"
}
```

Timestamps should be valid ISO 8601 values with timezone information. When testing the AI module's local dataset-loading workflow, keep all three JSON dataset files in the repository's `datasets/` directory.

---

## Running Tests

The AI module has a Pytest test suite covering schemas, individual agents, orchestration, and related behavior.

Run the tests from the `ai_module` directory with its virtual environment activated:

```bash
PYTHONPATH=. pytest -q
```

To run only the trend-analysis tests:

```bash
PYTHONPATH=. pytest -q tests/test_trend_analysis_agent.py
```

---

## Configuration and Security Notes

- Keep `backend/.env`, `ai_module/.env`, and the root `.env` local. Do not commit API keys, database credentials, or production secrets.
- Variables prefixed with `VITE_` are included in the client-side frontend build. Never put secrets in `VITE_*` variables.
- Use a strong, private `SECRET_KEY` instead of the development placeholder.
- Restrict MongoDB Atlas network access and database credentials appropriately.
- Keep the `AI_SERVICE_URL` in the backend configuration aligned with the host and port used to run the AI module.
- The frontend must use `VITE_API_MODE=real` and the correct `VITE_API_BASE_URL` to call the running backend rather than the mock API.

---

## Project

**AI-Driven Product Assistant** — Infosys Springboard internship project.

