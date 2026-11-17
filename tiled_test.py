from tiled.client import from_uri
from tiled.client.composite import CompositeClient
from tiled.client.container import Container
from tiled.queries import Comparison, Eq

TILED_URL = "https://tiled.diamond.ac.uk"

beamline = "i15-1"

instrument_session = "cm44163-4"
proposal_code = "cm"
proposal_number = "44163"

scan_number = 100245

client = from_uri(uri=TILED_URL, include_data_sources=True)
client = client[f"/{beamline}/{proposal_code}{proposal_number}/{instrument_session}"]
