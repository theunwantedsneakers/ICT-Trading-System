import time
from main import mode_mtf_live

X = 148  # number of times to run>>> 
INTERVAL = 60 # seconds>>>>>> 
for i in range(X):  
    print(f"Run {i+1} of {X}")
    mode_mtf_live("NQ") 
    time.sleep(INTERVAL)