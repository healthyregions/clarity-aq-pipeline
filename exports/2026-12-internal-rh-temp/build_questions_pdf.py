import sys
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.graphics.shapes import Drawing, Rect
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether

out = sys.argv[1]
import os
BOX = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'checkbox.png')
ss = getSampleStyleSheet()
body = ParagraphStyle('body', parent=ss['Normal'], fontName='Helvetica', fontSize=10, leading=14, spaceAfter=4)
small = ParagraphStyle('small', parent=body, fontSize=9, leading=12)
h1 = ParagraphStyle('h1', parent=ss['Title'], fontName='Helvetica-Bold', fontSize=17, leading=21, alignment=0, spaceAfter=4)
h2 = ParagraphStyle('h2', parent=ss['Heading2'], fontName='Helvetica-Bold', fontSize=12.5, leading=16, spaceBefore=12, spaceAfter=4,
                    textColor=colors.HexColor('#1f3a5f'))
q = ParagraphStyle('q', parent=body, fontName='Helvetica-Bold', fontSize=10.5, leading=14, spaceBefore=8, spaceAfter=3)
opt = ParagraphStyle('opt', parent=body, leftIndent=14, spaceAfter=2)
meta = ParagraphStyle('meta', parent=body, textColor=colors.HexColor('#555555'), fontSize=9.5)

GRID = colors.HexColor('#c8cfd8')
HEAD = colors.HexColor('#e8edf3')


def table(rows, widths):
    data = [[Paragraph(str(c), small) for c in r] for r in rows]
    t = Table(data, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), HEAD),
        ('GRID', (0, 0), (-1, -1), 0.5, GRID),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('TOPPADDING', (0, 0), (-1, -1), 3), ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
    ]))
    return t


def question(num, title, context, options=None, extra=None, lead=None):
    parts = (lead or []) + [Paragraph(f'{num}. {title}', q), Paragraph(context, body)]
    if extra is not None:
        parts += [Spacer(1, 3), extra, Spacer(1, 3)]
    for o in options or []:
        parts.append(Paragraph(f'<img src="{BOX}" width="8.5" height="8.5" valign="-1"/>&nbsp;&nbsp; ' + o, opt))
    return KeepTogether(parts)


s = []
s.append(Paragraph('Clarity Historical Export: Questions for the Research Team', h1))
s.append(Paragraph('Internal temperature and relative humidity, hourly means, Sep 2025 to Sep 2026 &nbsp;|&nbsp; Prepared 7 Dec 2026', meta))
s.append(Spacer(1, 6))

s.append(Paragraph('Why we are asking', h2))
s.append(Paragraph(
    'Clarity allows only 30 historical reports per organization per day, so we want to get the request right the first time. '
    'We plan to submit <b>one report for the whole period</b>. Before we do, we need answers to the questions below. '
    'Most of them come from comparing the sensors reporting today with an earlier snapshot of our network.', body))

s.append(Paragraph('Planned request', h2))
s.append(table([
    ['Setting', 'Planned value'],
    ['Metrics', 'Internal relative humidity and internal temperature only (relHumidInternal1HourMean, temperatureInternal1HourMean). '
                'Ambient temperature and humidity, pressure and wind are left out.'],
    ['Resolution', '1-hour means'],
    ['Period', 'Start 2025-09-01 00:00 UTC; end before 2026-09-02 00:00 UTC (that is, through Sep 1, 2026 23:59)'],
    ['Sensors', 'All Clarity nodes that reported during the period. Reference sites removed.'],
    ['Format', 'CSV (wide), the same layout as the sample file. Each metric has qcAssessment, qcFlags, raw, status and value columns.'],
    ['Expected size', 'About 2.4 million rows'],
], [1.25 * inch, 5.25 * inch]))

s.append(Paragraph('What we found', h2))
s.append(Paragraph(
    'A 24-hour test pull returned <b>285 Clarity nodes</b>, not the 277 you mentioned. All 285 reported both metrics, '
    'with no missing values and no QC flags. The set of nodes has changed since our Nov 2025 snapshot, which had 286 nodes:', body))
s.append(table([
    ['Change since Nov 2025', 'Nodes'],
    ['Added (13)', 'Collocation units: Washington HS 1-3, Northbrook 1-3, Schiller Park 1-3. '
                   'Also Beverly 1, West Lawn 1, Uptown 2, and a new Near North Side 4.'],
    ['Hotswap spares (10)', 'Hotswap #1 to #10. They reported in Nov 2025 and have no device attached now.'],
    ['Offline now (4)', 'Hyde Park 2, Austin 1, West Town 2 and Loop 1. Each still has a device assigned but sent no data in the last 3 days.'],
    ['Replaced (1)', 'Near North Side 4 has a new datasource ID, so its history is split across two IDs.'],
], [1.6 * inch, 4.9 * inch]))
s.append(Spacer(1, 4))
s.append(Paragraph(
    'None of the simple ways of counting gives exactly 277. The Nov 2025 nodes minus the hotswap spares gives 276. '
    'Today\'s 285 minus all 12 collocation units (including the 3 Mayfair units) gives 273. '
    'Because the request covers everything that reported during the period, the file will probably contain <b>more than 285</b> node IDs.', body))

s.append(question(1, 'Where does the count of 277 nodes come from?',
    'If you have a fixed list of node IDs or names, please send it and we will use that list for the export. '
    'If 277 was a count on a particular date, tell us the date.',
    ['We will send a list of nodes', 'It was a count on this date: ____________', 'Not important; include every node'],
    lead=[Paragraph('Questions', h2)]))

s.append(question(2, 'Should the hotswap spares be included?',
    'The 10 hotswap units reported temporarily, presumably while a deployed node was being repaired. '
    'Their data comes from whatever site they were standing in at, under the "Hotswap #" name.',
    ['Drop them', 'Keep them as separate sensors', 'Keep them and label each with the site it was covering (you may need to tell us which site that was)']))

s.append(question(3, 'Should the collocation units be included?',
    'Twelve nodes are colocated with regulatory reference monitors for calibration: Mayfair, Northbrook, Schiller Park and Washington HS, three units each. '
    'Several sit outside Chicago. They are usually left out of neighborhood-level analysis.',
    ['Drop them', 'Keep them', 'Keep them, flagged in a separate column']))

s.append(question(4, 'Should nodes that are retired or offline now be included?',
    'Nodes that stopped reporting partway through the year will still have data for the months they were running.',
    ['Include any node with data in the period', 'Include only nodes that are reporting today']))

s.append(question(5, 'Should Near North Side 4 be combined into one series?',
    'This site has two datasource IDs (old DDDYC7764, new DSSQU9498).',
    ['Combine them under one site', 'Keep them separate as delivered']))

s.append(question(6, 'Which end date do you want?',
    '"Through Sep 1, 2026 23:59" covers 12 months plus one day.',
    ['Through Sep 1, 2026 23:59 UTC (as written)', 'Through Aug 31, 2026 23:59 UTC (exactly 12 months)']))

s.append(question(7, 'How should the output be delivered?',
    'A single file of roughly 2.4 million rows is large to open in Excel. Excel stops at about 1 million rows.',
    ['One compressed CSV (.csv.gz)', 'One CSV per month', 'Parquet (for R or Python users)']))

s.append(question(8, 'Is the hourly time format OK?',
    'Hourly data has two time columns, startOfPeriod and endOfPeriod, where the minute-level sample had a single "time" column.',
    ['Keep startOfPeriod and endOfPeriod', 'Rename startOfPeriod to "time" and drop endOfPeriod']))

s.append(question(9, 'Do you want the QC columns?',
    'Each metric comes with five columns: qcAssessment, qcFlags, raw, status and value. '
    'In our test, every row was "valid" with no flags, so most users only need value.',
    ['Keep all five columns (as in the sample)', 'Keep only value and status']))

s.append(Paragraph('For your information', h2))
s.append(Paragraph(
    '<b>"Internal" means inside the sensor housing.</b> These readings are useful for checking sensor health and data quality. '
    'They run warmer and drier than the outdoor air and are not a substitute for ambient weather data.', body))
s.append(Paragraph(
    '<b>Wind and Black Carbon tags.</b> In Clarity, five nodes are tagged "Wind" and several are tagged "Black Carbon". '
    'We queried those five with every metric turned on. None returned wind, ambient temperature or humidity, pressure, or black carbon values. '
    'Four of them reported normally for the past 3 days; Loop 1 sent no data at all. '
    'The tags were added by hand and don\'t indicate working hardware. We are leaving these metrics out of the request.', body))

doc = SimpleDocTemplate(out, pagesize=letter, leftMargin=0.9 * inch, rightMargin=0.9 * inch,
                        topMargin=0.8 * inch, bottomMargin=0.8 * inch,
                        title='Clarity Historical Export: Questions for the Research Team')


def footer(c, d):
    c.saveState(); c.setFont('Helvetica', 8); c.setFillColor(colors.HexColor('#777777'))
    c.drawRightString(letter[0] - 0.9 * inch, 0.5 * inch, f'Page {d.page}'); c.restoreState()


doc.build(s, onFirstPage=footer, onLaterPages=footer)
print('wrote', out)
