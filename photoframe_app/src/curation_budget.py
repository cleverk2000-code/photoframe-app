"""PhotoFrame-only UTC upper reservations for explicitly selected Workers AI."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path


class CloudBudget:
    def __init__(self,directory=None):
        self.path=Path(directory)/"workers-ai-local-budget.json" if directory is not None else None
        self.data={}

    def reserve(self,kind,amount,limit):
        today=datetime.now(timezone.utc).date().isoformat()
        try:
            value=json.loads(self.path.read_text()) if self.path and self.path.exists() else self.data
            if value.get("day")!=today:value=dict(day=today,reserved=0,calls={})
            calls=value["calls"]
            used=calls.get(kind,0)
            if used>=limit or value["reserved"]+amount>9000:return False
            value["reserved"]+=amount
            calls[kind]=used+1
            if self.path:
                temp=self.path.with_suffix(".tmp")
                fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
                with os.fdopen(fd,"w") as handle:json.dump(value,handle)
                os.replace(temp,self.path)
            self.data=value
            return True
        except (OSError,ValueError,TypeError,AttributeError,KeyError):
            return False
