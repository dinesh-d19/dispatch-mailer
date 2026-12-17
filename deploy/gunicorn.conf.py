# gunicorn -c deploy/gunicorn.conf.py app:app
#
# ONE worker, several threads. The app keeps state in its own process that more
# workers would each hold a different copy of: the OCR reader (a warm child
# process), the send queue, and the record of sign-in tokens already used —
# with two workers a token could be accepted once by each.
bind = "127.0.0.1:8092"
workers = 1
threads = 8
# A big scanned bundle is parsed inside the upload request.
timeout = 180
graceful_timeout = 30
accesslog = "-"
errorlog = "-"
