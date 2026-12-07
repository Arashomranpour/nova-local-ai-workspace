"""Direct Open-Meteo weather lookup (no LLM, no API key)."""
import requests


def get_weather(location):
    """Fetch weather directly from Open-Meteo; no LLM or API key required."""
    query = (location or "").strip()
    if not query:
        return {"ok": False, "error": "Enter a city or place name."}
    try:
        geo = requests.get("https://geocoding-api.open-meteo.com/v1/search", params={"name": query, "count": 1, "language": "en", "format": "json"}, timeout=15)
        geo.raise_for_status()
        places = geo.json().get("results") or []
        if not places:
            return {"ok": False, "error": f"Could not find a location matching '{query}'. Try adding the country."}
        place = places[0]
        forecast = requests.get("https://api.open-meteo.com/v1/forecast", params={
            "latitude": place["latitude"], "longitude": place["longitude"],
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,is_day,precipitation,weather_code,wind_speed_10m,wind_direction_10m",
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "timezone": "auto", "forecast_days": 1
        }, timeout=15)
        forecast.raise_for_status()
        data = forecast.json(); current = data.get("current", {}); daily = data.get("daily", {})
        codes = {0:"Clear sky",1:"Mainly clear",2:"Partly cloudy",3:"Overcast",45:"Fog",48:"Depositing rime fog",51:"Light drizzle",53:"Drizzle",55:"Dense drizzle",61:"Slight rain",63:"Rain",65:"Heavy rain",71:"Slight snow",73:"Snow",75:"Heavy snow",80:"Rain showers",81:"Rain showers",82:"Heavy rain showers",95:"Thunderstorm",96:"Thunderstorm with hail",99:"Thunderstorm with heavy hail"}
        return {"ok": True, "provider":"Open-Meteo", "location":place.get("name"), "admin1":place.get("admin1"), "country":place.get("country"),
            "temperature_c":current.get("temperature_2m"), "feels_like_c":current.get("apparent_temperature"),
            "condition":codes.get(current.get("weather_code"), "Unknown conditions"), "humidity_percent":current.get("relative_humidity_2m"),
            "wind_kph":current.get("wind_speed_10m"), "wind_direction":current.get("wind_direction_10m"),
            "precipitation_mm":current.get("precipitation"), "today_high_c":(daily.get("temperature_2m_max") or [None])[0],
            "today_low_c":(daily.get("temperature_2m_min") or [None])[0],
            "rain_probability_percent":(daily.get("precipitation_probability_max") or [None])[0],
            "local_time":current.get("time"), "timezone":data.get("timezone")}
    except requests.RequestException as exc:
        return {"ok":False, "error":f"Weather service request failed: {exc}"}
    except (KeyError, ValueError, IndexError) as exc:
        return {"ok":False, "error":f"Could not parse weather response: {exc}"}
