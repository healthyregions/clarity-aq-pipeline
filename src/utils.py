import json
import os
import subprocess
import sys
import traceback
from decimal import Decimal

# timedelta for microseconds/days/hours, relativedelta for months/years
from datetime import date, datetime, UTC, timedelta
from typing import Any, Optional

from dateutil.parser import isoparse
from dateutil.relativedelta import relativedelta

import duckdb
import pandas as pd
from pandas import DataFrame
from pathlib import Path

from config import log, LOCAL_OUTPUT_DIR

# For Pandas > 3.0.0, DType==string is not yet well-supported
pd.options.future.infer_string = False

def isoformat(dt):
    return dt.strftime('%Y-%m-%dT%H:%M:%S.000Z')


# Season label suffix => (start month, number of months). Winter starts in December of the
# PREVIOUS year (e.g. 2027-winter = Dec 2026 - Feb 2027), matching scripts/*_qa_qc.R
SEASON_MONTHS = {'spring': (3, 3), 'summer': (6, 3), 'autumn': (9, 3), 'fall': (9, 3), 'winter': (12, 3)}


# Given an averaging type and its date label, return the (first day, last day) of that period,
# or None if the label can't be parsed (or the type isn't an averaged period, e.g. 'hour')
#   day    => 2026-01-01        week   => 2026-W06 (ISO week)
#   month  => 2026-01           season => 2026-spring, 2027-winter
#   year   => 2026
def get_period_bounds(period_type: str, label) -> Optional[tuple[date, date]]:
    label = str(label).strip()
    try:
        if period_type == 'day':
            first = date.fromisoformat(label[:10])
            return first, first
        if period_type == 'week':
            year, week = label.split('-W')
            first = date.fromisocalendar(int(year), int(week), 1)
            return first, first + timedelta(days=6)
        if period_type == 'month':
            year, month = label.split('-')[:2]
            first = date(int(year), int(month), 1)
            return first, first + relativedelta(months=1) - timedelta(days=1)
        if period_type == 'season':
            year, season = label.split('-')
            start_month, n_months = SEASON_MONTHS[season.lower()]
            first = date(int(year) - 1 if season.lower() == 'winter' else int(year), start_month, 1)
            return first, first + relativedelta(months=n_months) - timedelta(days=1)
        if period_type == 'year':
            year = int(float(label))
            return date(year, 1, 1), date(year, 12, 31)
    except (ValueError, KeyError):
        return None
    return None


# Return the first and last calendar days (UTC) that lie entirely within [start_time, end_time].
#   start_time / end_time are ISO 8601 strings; end_time=None means "now"
#   end_time may be inclusive (e.g. 2026-01-31T23:59:59.000Z) or exclusive (e.g. 2026-02-01T00:00:00Z)
def get_fully_covered_days(start_time: str, end_time: Optional[str]) -> tuple[date, date]:
    start = isoparse(start_time)
    end = isoparse(end_time) if end_time else datetime.now(UTC)
    if start.tzinfo is None:
        start = start.replace(tzinfo=UTC)
    if end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    start, end = start.astimezone(UTC), end.astimezone(UTC)

    start_midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
    first_day = start.date() if start == start_midnight else start.date() + timedelta(days=1)
    # Allow up to 1s short of midnight, since end times are written as 23:59:59.000Z
    last_day = (end + timedelta(seconds=1)).date() - timedelta(days=1)
    return first_day, last_day


# Drop averaged rows (day / week / month / season / year) whose period is not entirely inside the
# range of data that was fetched for this run. Otherwise a run that only fetched part of a period
# (e.g. a monthly run that starts on a Tuesday holds 6 of that week's 7 days) would pass the R
# script's validity threshold and then overwrite the complete average already stored in S3.
# Hourly rows are always kept. Rows with an unrecognized type or label are kept as-is.
def drop_partial_periods(measurements_df: DataFrame, start_time: str, end_time: Optional[str]) -> DataFrame:
    first_day, last_day = get_fully_covered_days(start_time, end_time)

    def is_fully_covered(row):
        if row['type'] == 'hour':
            return True
        bounds = get_period_bounds(row['type'], row['date'])
        if bounds is None:
            return True
        return first_day <= bounds[0] and bounds[1] <= last_day

    keep = measurements_df.apply(is_fully_covered, axis=1) if len(measurements_df) else pd.Series([], dtype=bool)
    dropped = measurements_df[~keep]
    if len(dropped) > 0:
        summary = dropped.groupby('type', observed=True)['date'].unique()
        for period_type, labels in summary.items():
            log.info(f'  Dropping partial {period_type} averages not fully inside {first_day} - {last_day}: {sorted(map(str, labels))}')
    return measurements_df[keep]

# Use now's date to find start hour 3+ hours ago and the end of the current hour
#   Used for --recent
def get_current_3_hours_dates():
    start_of_current_hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    end_of_previous_hour = start_of_current_hour - timedelta(microseconds=1)

    start_of_three_hours_ago = start_of_current_hour - timedelta(hours=3)
    return isoformat(start_of_three_hours_ago), isoformat(end_of_previous_hour)

# TODO: is this needed??
# Use now's date to find start and end of previous week
#   Used for manual debugging and data verification
def get_previous_3_hours_dates():
    start_of_hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    start_of_three_hours_ago = start_of_hour - timedelta(hours=3)
    end_of_three_hours_ago = start_of_three_hours_ago - timedelta(microseconds=1)
    start_of_six_hours_ago = start_of_three_hours_ago - timedelta(hours=3)

    return isoformat(start_of_six_hours_ago), isoformat(end_of_three_hours_ago)

# Use today's date to find start and end of previous week
#   Used for --recent --daily
def get_current_day_dates():
    today_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    today_end = today_start + timedelta(days=1) - timedelta(microseconds=1)

    return isoformat(today_start), isoformat(today_end)

# Use today's date to find start and end of previous week
#   Used for --historical --daily
def get_previous_day_dates():
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday_start = today - timedelta(days=1)
    yesterday_end = today - timedelta(microseconds=1)

    return isoformat(yesterday_start), isoformat(yesterday_end)

# Use today's date to find start and end of previous week
#   Used for --recent --weekly
def get_current_week_dates():
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    current_week_start = today - timedelta(days=today.weekday())
    current_week_end = current_week_start + timedelta(days=7) - timedelta(microseconds=1)

    return isoformat(current_week_start), isoformat(current_week_end)


# Use today's date to find start and end of previous week
#   Used for --historical --weekly
def get_previous_week_dates():
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    previous_week_start = today - timedelta(days=7+today.weekday())
    previous_week_end = previous_week_start + timedelta(days=7) - timedelta(microseconds=1)

    return isoformat(previous_week_start), isoformat(previous_week_end)


# Use today's date to find start and end of previous week
#   Used for --recent --monthly
def get_current_month_dates():
    current_month_start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    current_month_end = current_month_start + relativedelta(months=1)

    return isoformat(current_month_start), isoformat(current_month_end)


# Use today's date to find start and end of previous week
#   Used for --historical --monthly
def get_previous_month_dates():
    current_month_start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    previous_month_start = current_month_start - relativedelta(months=1)
    previous_month_end = current_month_start - timedelta(microseconds=1)

    return isoformat(previous_month_start), isoformat(previous_month_end)


# For simplicity, "season" is currently defined as a set of months (meteorological seasons, UTC).
# The R scripts label these {year}-spring / -summer / -autumn / -winter, where December counts
# toward the following year's winter (e.g. Dec 2026 - Feb 2027 => 2027-winter)
#   spring => March / April / May
#   summer => June / July / August
#   autumn => September / October / November
#   winter => December / January / February
def get_seasonal_boundaries(date=datetime.now(UTC)):
    month_start = date.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month = month_start.month
    year = month_start.year

    return {
        'spring': (datetime(year, 3, 1, tzinfo=UTC), datetime(year, 6, 1, tzinfo=UTC) - timedelta(microseconds=1)),
        'summer': (datetime(year, 6, 1, tzinfo=UTC), datetime(year, 9, 1, tzinfo=UTC) - timedelta(microseconds=1)),
        'autumn': (datetime(year, 9, 1, tzinfo=UTC), datetime(year, 12, 1, tzinfo=UTC) - timedelta(microseconds=1)),

        # Winter may use last year or next year
        #   month == 12  =>  we are early in the winter, it will last until next year
        #   month != 12 =>  we are late in the winter, it has gone on since last year
        'winter': (
            datetime(year if month == 12 else year - 1, 12, 1, tzinfo=UTC),
            datetime(year + 1 if month == 12 else year, 3, 1, tzinfo=UTC) - timedelta(microseconds=1)
        ),
    }


# Given a date, return the name of the season that it falls into
def get_season(date=datetime.now(UTC)):
    seasonal_bounds = get_seasonal_boundaries(date=date)
    for season in seasonal_bounds:
        (season_start, season_end) = seasonal_bounds[season]
        if season_start <= date <= season_end:
            return season

    return None


# Compute today's timestamp, use that to find first microsecond of the previous season
def get_previous_season_dates():
    # Compute all seasonal boundaries
    seasonal_bounds = get_seasonal_boundaries()
    current_season = get_season()
    (current_season_start, current_season_end) = seasonal_bounds[current_season]

    # Arbitrarily subtract 2 days (any number > 1 will do)
    a_day_last_season = current_season_start - timedelta(days=2)
    previous_season = get_season(date=a_day_last_season)
    # Use the boundaries for the previous season's own date: in Jan/Feb, today's boundaries
    # would put "autumn" in the current year (in the future) instead of last year
    (previous_season_start, previous_season_end) = get_seasonal_boundaries(date=a_day_last_season)[previous_season]

    return isoformat(previous_season_start), isoformat(previous_season_end)


# Compute today's timestamp, use that to find first microsecond of the current season
def get_current_season_dates():
    current_month_start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    seasonal_bounds = get_seasonal_boundaries(date=current_month_start)
    current_season = get_season(date=current_month_start)
    (current_season_start, current_season_end) = seasonal_bounds[current_season]

    return isoformat(current_season_start), isoformat(current_season_end)


# Compute today's timestamp, use that to find first microsecond of the previous year
def get_previous_year_dates():
    current_year_start = datetime.now(UTC).replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    previous_year_start  = current_year_start - relativedelta(years=1)
    previous_year_end  = current_year_start - timedelta(microseconds=1)

    return isoformat(previous_year_start), isoformat(previous_year_end)

# Compute today's timestamp, use that to find first microsecond of the current year
def get_current_year_dates():
    current_year_start = datetime.now(UTC).replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    current_year_end  = current_year_start + relativedelta(years=1) - timedelta(microseconds=1)

    return isoformat(current_year_start), isoformat(current_year_end)


def truncate(full_str: str|list[any], limit = 20):
    return f'{full_str[:limit]}...' if len(full_str) > limit else full_str

def run_r_script(scriptPath: str, inputFile: str, metricName: str, minObsPerHour: int, colName: Optional[str]):
    #try:
        output = subprocess.check_output([
            'Rscript',
            scriptPath,
            metricName,
            inputFile,
            minObsPerHour,
            colName
        ], universal_newlines=True, stderr=subprocess.PIPE)
        print(output.strip())

    # except subprocess.CalledProcessError as ex:
    #     log.error('R script failed. Error:', ex.stderr)
    #     traceback.print_exc()
    #     sys.exit(500)
    # except FileNotFoundError as ex:
    #     log.error(f'ERROR: File not found - {str(ex)}')
    #     traceback.print_exc()
    #     sys.exit(404)
    # except Exception as ex:
    #     log.error(f'ERROR: Rscript encountered an unknown exception: {str(ex)}')
    #     traceback.print_exc()
    #     sys.exit(501)


def merge_temporal_averages_to_df(metric_name, op_defn):
    # TODO: hard-coded paths? is this ok?
    renameColumns = op_defn['renameColumns'] if 'renameColumns' in op_defn else {}


    # Ensure column consistency: n_valid, type, date, is_valid, mean_pm25
    log.info(f'Compiling hourly sensor data...')
    hourly = pd.read_csv(f'data/{metric_name}-summary-hourly.csv').rename(columns=renameColumns)
    hourly['type'] = 'hour'

    # TODO: Use ISO 8601 Format indicating UTC timezone? browser needs special handling otherwise
    # Currently using something more akin to ISO 9705
    # hourly['date'] = hourly['date'].map(lambda d: dateutil.parser.isoparse(d).isoformat() + 'Z')

    # Ensure column consistency: n_valid, type, date, is_valid, mean_pm2
    log.info(f'Compiling daily sensor data...')
    daily = pd.read_csv(f'data/{metric_name}-summary-daily.csv').rename(columns=renameColumns)
    daily['type'] = 'day'

    # Ensure column consistency: n_valid, type, date, is_valid, mean_pm2
    log.info(f'Compiling weekly sensor data...')
    weekly = pd.read_csv(f'data/{metric_name}-summary-weekly.csv').rename(columns=renameColumns)
    weekly['type'] = 'week'

    # Ensure date in the correct format - 2025-W10, 2025-W09, etc
    weekly['date'] = weekly['date'].map(lambda d: d.split('-')[0] + '-W' + d.split('-')[1][1:].zfill(2))

    # Ensure column consistency: n_valid, type, date, is_valid, mean_pm2
    log.info(f'Compiling monthly sensor data...')
    monthly = pd.read_csv(f'data/{metric_name}-summary-monthly.csv').rename(columns=renameColumns)
    monthly['type'] = 'month'

    # Ensure date in the correct format - 2025-10, 2025-09, etc
    monthly['date'] = monthly['date'].map(lambda d: d.split('-')[0] + '-' + d.split('-')[1].zfill(2))

    # Ensure column consistency: n_valid, type, date, is_valid, mean_pm2
    log.info(f'Compiling seasonal sensor data...')
    seasonal = pd.read_csv(f'data/{metric_name}-summary-seasonal.csv').rename(columns=renameColumns)
    seasonal['type'] = 'season'

    # Ensure date in the correct format - 2025-winter, 2025-spring, etc
    #seasonal['date'] = seasonal['date'].map(lambda d: d.split('-')[0] + '-' + d.split('-')[1][1:].zfill(2))

    # Ensure column consistency: n_valid, type, date, is_valid, mean_pm2
    log.info(f'Compiling yearly sensor data...')
    yearly = pd.read_csv(f'data/{metric_name}-summary-yearly.csv').rename(columns=renameColumns)
    yearly['type'] = 'year'

    # Concatenate all rows of different types into single dataframe
    return pd.concat([yearly, seasonal, monthly, weekly, daily, hourly])


# Spatially join sensor locations (locationLatitude/locationLongitude) against the Chicago
# boundaries used by the frontend, adding ward, community, comarea, and zip columns
def assign_spatial_groups(df: pd.DataFrame):
    log.info('Assigning groups (ward, community, comarea, zip)...')
    import geopandas as gpd
    from shapely.geometry import Point

    # Step 1: Convert the pandas DataFrame into a GeoDataFrame
    # GeoJSON uses longitude first (X), then latitude (Y)
    geometry = [Point(xy) for xy in zip(df["locationLongitude"], df["locationLatitude"])]
    gdf_locations = gpd.GeoDataFrame(df, geometry=geometry, crs="EPSG:4326")

    # Step 2: Load the boundary GeoJSON files
    # Use same boundaries as the frontend, we can fetch these directly from github
    # TODO: should we cache this? are we at risk for ratelimiting?
    path_prefix = 'https://raw.githubusercontent.com/healthyregions/chi-air/refs/heads/main/public/geojson/'
    gdf_wards = gpd.read_file(f"{path_prefix}/boundaries_wards_2023_.geojson")
    gdf_communities = gpd.read_file(f"{path_prefix}/community_areas.geojson")
    gdf_zips = gpd.read_file(f"{path_prefix}/chiZipCodes.geojson")

    # Step 3: Map your specific GeoJSON property names to target column names
    # Ensure these match the exact keys inside your files' "properties" objects
    gdf_wards = gdf_wards[["ward", "geometry"]]  # e.g., property is "ward"
    gdf_communities = gdf_communities[["community", "area_numbe", "geometry"]]  # "community" => name, "area_numbe" => area number
    gdf_zips = gdf_zips[["zip", "geometry"]]  # e.g., property is "zip"
    gdf_communities.rename(columns={'area_numbe': 'comarea'}, inplace=True)

    # Step 4: Perform sequential spatial joins (Point-in-Polygon)
    # "left" ensures you keep all locations even if they fall outside a boundary
    final_gdf = gpd.sjoin(gdf_locations, gdf_wards, how="left", predicate="within")
    final_gdf = final_gdf.drop(columns=["index_right"])  # Drop index artifact from first join

    final_gdf = gpd.sjoin(final_gdf, gdf_communities, how="left", predicate="within")
    final_gdf = final_gdf.drop(columns=["index_right"])

    final_gdf = gpd.sjoin(final_gdf, gdf_zips, how="left", predicate="within")
    final_gdf = final_gdf.drop(columns=["index_right"])

    # Step 5: Clean up and save back to Parquet
    # Drop the spatial geometry column to revert to a standard Pandas DataFrame
    return pd.DataFrame(final_gdf).drop(columns=["geometry"])
    #final_df = pd.DataFrame(final_gdf).drop(columns=["geometry"])
    #final_df.to_parquet("locations_with_boundaries.parquet")


def redact(redactable: Any, key_name: str = '', limit = 20):
    if isinstance(redactable, dict):
        # Create a deep copy of input object
        if key_name == '':
            raise ValueError(
                'ERROR: redacting dictionary requires a key_name to redact. Provide a key_name to redact the value.')
        elif key_name in redactable:
            # key was found - redact the value
            return {**redactable, f'{key_name}': truncate(full_str=redactable[key_name], limit=limit)}
        else:
            return redactable  # key was not found - return noop
    if isinstance(redactable, str):
        # key_name ignored, since value is a string
        return truncate(full_str=redactable, limit=limit)
    else:
        raise TypeError(f'ERROR: unrecognized type - {type(redactable).__name__}')


def combine_dataset_rows(existing_df, data_to_merge):
    # Connect to an in-memory DuckDB database
    with duckdb.connect(database=':memory:') as con:
        con.execute("""
            CREATE OR REPLACE TABLE combined_metrics AS
            SELECT * FROM existing_df
            UNION BY NAME
            SELECT * FROM data_to_merge
        """)

        return con.execute("SELECT * FROM combined_metrics").fetchdf()



def merge_new_data(existing_df, data_to_merge):
    # Determine UNION of columns
    left_columns = [col for col in existing_df.columns.tolist() if col not in ['type','date']]
    right_columns = [col for col in data_to_merge.columns.tolist() if col not in ['type','date']]

    # Convert to set for uniqueness
    all_sensor_ids = list(set(left_columns + right_columns))
    all_sensor_ids.sort()

    # Loop over columns to build up our clauses
    # Coalesce all column values where possible
    sensor_col_names = ""
    coalesce_columns_clause = ""
    for id in all_sensor_ids:
        if id in left_columns and id in right_columns:
            sensor_col_names += f"COALESCE(r.{id}, l.{id}), "
            coalesce_columns_clause += f"{id} = COALESCE(s.{id}, t.{id}), "
        if id in left_columns and id not in right_columns:
            sensor_col_names += f"l.{id}, "
            coalesce_columns_clause += f"{id} = t.{id}, "
        if id not in left_columns and id in right_columns:
            sensor_col_names += f"r.{id}, "
            coalesce_columns_clause += f"{id} = s.{id}, "

    # Patch existing data with new data; returns union of both
    keys = ['type', 'date']
    existing_df = existing_df.set_index(keys)
    data_to_merge = data_to_merge.set_index(keys)
    merged_df = data_to_merge.combine_first(existing_df).reset_index()

    # Define custom categories for the "type" column, maintain this order
    custom_order = ['year', 'season', 'month', 'week', 'day', 'hour']  # order by least to most rows
    merged_df['type'] = pd.Categorical(merged_df['type'], categories=custom_order, ordered=True)
    merged_df['date'] = merged_df['date'].astype('str')

    # Sensor values are always stored as doubles. Without this, a run with no daily/weekly rows can
    # leave whole-number values (e.g. AQI) as object/int columns instead of float64.
    sensor_columns = [col for col in merged_df.columns if col not in ['type', 'date']]
    merged_df[sensor_columns] = merged_df[sensor_columns].apply(pd.to_numeric, errors='coerce').astype('float64')

    # Sort by type, then newest first within each type for optimal retrieval of latest metrics.
    # Sort on when each period starts, not its label: season labels don't sort chronologically
    # as text ("2027-winter" starts Dec 2026, before "2027-spring"). The label is the tiebreaker,
    # so hours keep their order within a day and every other type keeps its existing order.
    sort_keys = pd.DataFrame({
        'type': merged_df['type'],
        'period_start': [(bounds[0].isoformat() if (bounds := get_period_bounds(t, d)) else '')
                         for t, d in zip(merged_df['type'].astype(str), merged_df['date'])],
        'date': merged_df['date'],
    }, index=merged_df.index)
    order = sort_keys.sort_values(by=['type', 'period_start', 'date'], ascending=[False, False, False]).index
    return merged_df.loc[order]


def calculate_average(existing_df, start_date, end_date):
    # Connect to an in-memory DuckDB database
    with duckdb.connect(database=':memory:') as con:
        all_days = con.execute("SELECT * FROM existing_df where type='day'").fetchdf()

        return all_days


# Data cleanup process will be written in R
# It is likely that these cleanup scripts will expect CSV format
def read_csv(local_path: str, index_col=None):
    if index_col is not None:
        return pd.read_csv(local_path, index_col=index_col)
    return pd.read_csv(local_path)

def write_csv(local_path: str, df: DataFrame):
    df.to_csv(local_path)

def write_txt(local_path: str, data: str):
    with open(local_path, 'w') as f:
        f.write(data)


# Final pipeline output is likely to be JSON
# This ensures that final data is easily consumable by the frontend dashboard
def from_json(data: dict):
    return DataFrame(data)

def to_json(data: DataFrame):
    return data.to_json(orient='records')

def read_json_dict(path: str):
    with open(path, 'r') as f:
        return json.load(f)

def write_json_dict(path: str, data: dict):
    write_txt(path, data=json.dumps(data, indent=4, default=decimal_encoder))


# Likely needed to convert the cleaned data back to JSON
def convert_csv_to_json(path: str):
    base_path = Path(path).stem
    df = pd.read_csv(f'{base_path}.csv')
    df.to_json(f'{base_path}.json')


# Likely needed to convert the cleaned data back to JSON
# TODO: convert to 4-digit precision for latlong
def run_postprocessing(input_path: str, output_path: str):
    df = read_csv(input_path, index_col=0)
    return json.loads(to_json(df))


# Using a custom default function for json.dumps
def decimal_encoder(obj):
    if isinstance(obj, Decimal):
        return float(obj)
    raise TypeError(f"Object of type {obj.__class__.__name__} is not JSON serializable")

def csv_to_geojson(fetch_time):
    df = pd.read_csv(f'{fetch_time}.csv')
    df.to_json(f'{fetch_time}.json')

def to_geojson(locations, properties, fetch_time):
    return {
        'type': 'FeatureCollection',
        # ISO Timestamp of when we fetched the data from Clarity
        'timestamp': fetch_time,
        'features': [
            {
                'type': 'Feature',
                'properties': properties[loc['datasourceId']],
                'geometry': {
                    'type': 'Point',
                    'coordinates': [ loc['lon'], loc['lat'] ]
                }
            } for loc in locations
        ]
    }


def to_geojson_simple(data, locations, fetch_time):
    # Read all metrics from each datasource into a map of properties
    properties = {}

    for d in data:
        # The datasourceId for this sensor in Clarity's system
        datasourceId = d["datasourceId"]

        # ISO Timestamp of when Clarity fetched the metric from the sensor
        # Assumption: all metrics are collected at the same time
        collection_time = d['time']

        # Multiple lines will share a datasourceId for different metrics at different timestamps
        metric_name, metric_value = d['metric'], d['value']

        # Initialize this entry if it's not already present
        datasource_properties = properties[datasourceId] if datasourceId in properties else {
                "time": collection_time,
                "datasourceId": datasourceId,

                # Initialize empty values to ensure consistent geojson features
                # each of these will be the "value" from entry where "metric" == key
                "pm10ConcMassNowcast": None,
                "pm10ConcMassNowcastUsEpaAqi": None,
                "pm2_5ConcMassNowcast": None,
                "pm2_5ConcMassNowcastUsEpaAqi": None
            }

        # Assumption: data will always be ordered newest -> oldest
        if datasource_properties[metric_name] is None and collection_time > datasource_properties['time']:
            # Overwrite particular metric from this line if we haven't seen a value, or if this value is later
            # No need to preserve/store "raw" or "status"
            datasource_properties['time'] = collection_time
            datasource_properties[metric_name] = metric_value

        properties[datasourceId] = datasource_properties

    # iterate over locations to fill in latlong coordinates
    return to_geojson(locations, properties, fetch_time)


def to_geojson_historical(data, locations, fetch_time):
    # Read all metrics from each datasource into a map of properties
    properties = {}
    for d in data:
        # The datasourceId for this sensor in Clarity's system
        datasourceId = d["datasourceId"]

        # ISO Timestamp corresponds to when Clarity fetched the metric from the sensor
        collection_time = d['time']

        # Multiple lines will share a datasourceId for different metrics at different timestamps
        metric_name, metric_value = d['metric'], d['value']

        # Initialize this entry if it's not already present
        datasource_properties = properties[datasourceId] if datasourceId in properties else {
                "datasourceId": datasourceId,

                # Initialize empty values to ensure consistent geojson features
                # each line of CSV becomes a key-value in one of these maps
                # each entry maps an ISO timestamp to the "value" of the metric collected at that timestamp
                "pm10ConcMassNowcast": {},
                "pm10ConcMassNowcastUsEpaAqi": {},
                "pm2_5ConcMassNowcast": {},
                "pm2_5ConcMassNowcastUsEpaAqi": {}
            }

        # Overwrite particular metric value from this line
        # No need to preserve/store "raw" or "status"
        datasource_properties[metric_name][collection_time] = metric_value

        # Every new line yields new data, so we always save
        properties[datasourceId] = datasource_properties

    # iterate over locations to fill in latlong coordinates
    return to_geojson(locations, properties, fetch_time)


