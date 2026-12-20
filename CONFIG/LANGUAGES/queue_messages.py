"""Localizations for the queued-download notice and its callback."""
from typing import NamedTuple


class QueueMessages(NamedTuple):
    button: str
    waiting: str
    cancelled: str
    unavailable: str
    started: str


_TRANSLATIONS = {
    "en": QueueMessages("Remove from queue", "Request added to the queue. You can remove it before processing starts.", "Removed from the queue.", "This request has already started or is no longer queued.", "Processing started."),
    "ru": QueueMessages("Убрать из очереди", "Задача добавлена в очередь. Её можно убрать до начала обработки.", "Задача убрана из очереди.", "Задача уже началась или больше не в очереди.", "Обработка началась."),
    "ar": QueueMessages("إزالة من قائمة الانتظار", "أُضيف الطلب إلى قائمة الانتظار. يمكنك إزالته قبل بدء المعالجة.", "أُزيل الطلب من قائمة الانتظار.", "بدأت معالجة الطلب بالفعل أو لم يعد في قائمة الانتظار.", "بدأت المعالجة."),
    "in": QueueMessages("कतार से हटाएँ", "अनुरोध कतार में जोड़ दिया गया है। प्रोसेसिंग शुरू होने से पहले इसे हटा सकते हैं।", "अनुरोध कतार से हटा दिया गया है।", "अनुरोध की प्रोसेसिंग शुरू हो चुकी है या वह अब कतार में नहीं है।", "प्रोसेसिंग शुरू हो गई है।"),
    "zh": QueueMessages("移出队列", "请求已加入队列。处理开始前可以将其移出。", "请求已移出队列。", "请求已开始处理，或已不在队列中。", "已开始处理。"),
    "es": QueueMessages("Quitar de la cola", "La solicitud se añadió a la cola. Puedes quitarla antes de que se empiece a procesar.", "Solicitud eliminada de la cola.", "La solicitud ya se está procesando o ya no está en la cola.", "El procesamiento ha comenzado."),
    "fr": QueueMessages("Retirer de la file d’attente", "La demande a été ajoutée à la file d’attente. Vous pouvez la retirer avant le début du traitement.", "Demande retirée de la file d’attente.", "Le traitement de la demande a déjà commencé ou elle n’est plus dans la file d’attente.", "Le traitement a commencé."),
    "bn": QueueMessages("সারি থেকে সরান", "অনুরোধটি সারিতে যোগ করা হয়েছে। প্রক্রিয়া শুরু হওয়ার আগে এটি সরাতে পারবেন।", "অনুরোধটি সারি থেকে সরানো হয়েছে।", "অনুরোধটির প্রক্রিয়া শুরু হয়েছে অথবা এটি আর সারিতে নেই।", "প্রক্রিয়াকরণ শুরু হয়েছে।"),
    "pt": QueueMessages("Remover da fila", "A solicitação entrou na fila. Você pode removê-la antes de o processamento começar.", "Solicitação removida da fila.", "A solicitação já começou a ser processada ou não está mais na fila.", "O processamento começou."),
    "ur": QueueMessages("قطار سے ہٹائیں", "درخواست قطار میں شامل کر دی گئی ہے۔ کارروائی شروع ہونے سے پہلے اسے ہٹا سکتے ہیں۔", "درخواست قطار سے ہٹا دی گئی ہے۔", "درخواست پر کارروائی شروع ہو چکی ہے یا وہ اب قطار میں نہیں ہے۔", "کارروائی شروع ہو گئی ہے۔"),
    "id": QueueMessages("Hapus dari antrean", "Permintaan sudah masuk antrean. Anda bisa menghapusnya sebelum pemrosesan dimulai.", "Permintaan dihapus dari antrean.", "Permintaan sudah mulai diproses atau tidak lagi dalam antrean.", "Pemrosesan telah dimulai."),
    "ja": QueueMessages("キューから取り消す", "リクエストをキューに追加しました。処理が始まる前なら取り消せます。", "リクエストをキューから取り消しました。", "リクエストはすでに処理が始まっているか、キューにありません。", "処理を開始しました。"),
    "tl": QueueMessages("Alisin sa pila", "Nasa pila na ang kahilingan. Maaari mo itong alisin bago magsimula ang pagproseso.", "Inalis na ang kahilingan sa pila.", "Sinimulan na ang pagproseso sa kahilingan o wala na ito sa pila.", "Nagsimula na ang pagproseso."),
    "ha": QueueMessages("Cire daga jerin jira", "An sa buƙatar a jerin jira. Za ka iya cire ta kafin a fara sarrafa ta.", "An cire buƙatar daga jerin jira.", "An riga an fara sarrafa buƙatar, ko kuma ba ta cikin jerin jira.", "An fara sarrafa buƙatar."),
    "vi": QueueMessages("Xóa khỏi hàng đợi", "Yêu cầu đã được thêm vào hàng đợi. Bạn có thể xóa yêu cầu trước khi bắt đầu xử lý.", "Đã xóa yêu cầu khỏi hàng đợi.", "Yêu cầu đã bắt đầu được xử lý hoặc không còn trong hàng đợi.", "Đã bắt đầu xử lý."),
    "it": QueueMessages("Rimuovi dalla coda", "La richiesta è stata aggiunta alla coda. Puoi rimuoverla prima che inizi l’elaborazione.", "Richiesta rimossa dalla coda.", "L’elaborazione è già iniziata oppure la richiesta non è più in coda.", "L’elaborazione è iniziata."),
    "de": QueueMessages("Aus der Warteschlange entfernen", "Die Anfrage wurde zur Warteschlange hinzugefügt. Du kannst sie entfernen, bevor die Bearbeitung beginnt.", "Anfrage aus der Warteschlange entfernt.", "Die Anfrage wird bereits bearbeitet oder ist nicht mehr in der Warteschlange.", "Die Bearbeitung hat begonnen."),
    "tr": QueueMessages("Sıradan çıkar", "İstek sıraya alındı. İşleme başlamadan önce isteği sıradan çıkarabilirsin.", "İstek sıradan çıkarıldı.", "İstek işlenmeye başladı veya artık sırada değil.", "İşleme başladı."),
    "ko": QueueMessages("대기열에서 제거", "요청이 대기열에 추가되었습니다. 처리가 시작되기 전에 제거할 수 있습니다.", "요청을 대기열에서 제거했습니다.", "요청 처리가 이미 시작되었거나 요청이 더 이상 대기열에 없습니다.", "처리가 시작되었습니다."),
    "pl": QueueMessages("Usuń z kolejki", "Zadanie dodano do kolejki. Możesz je usunąć, zanim rozpocznie się przetwarzanie.", "Zadanie usunięto z kolejki.", "Przetwarzanie zadania już się rozpoczęło lub nie ma go już w kolejce.", "Przetwarzanie się rozpoczęło."),
    "uk": QueueMessages("Прибрати з черги", "Завдання додано до черги. Його можна прибрати до початку обробки.", "Завдання прибрано з черги.", "Обробка завдання вже почалася або його вже немає в черзі.", "Обробка розпочалася."),
    "fa": QueueMessages("حذف از صف", "درخواست به صف اضافه شد. می‌توانید پیش از شروع پردازش آن را حذف کنید.", "درخواست از صف حذف شد.", "پردازش درخواست آغاز شده است یا درخواست دیگر در صف نیست.", "پردازش آغاز شد."),
    "th": QueueMessages("นำออกจากคิว", "เพิ่มคำขอลงในคิวแล้ว คุณสามารถนำออกได้ก่อนเริ่มประมวลผล", "นำคำขอออกจากคิวแล้ว", "คำขอเริ่มประมวลผลแล้วหรือไม่อยู่ในคิวอีกต่อไป", "เริ่มประมวลผลแล้ว"),
    "uz": QueueMessages("Navbatdan olib tashlash", "So‘rov navbatga qo‘shildi. Ishlov berish boshlanmasidan oldin uni navbatdan olib tashlashingiz mumkin.", "So‘rov navbatdan olib tashlandi.", "So‘rovga ishlov berish boshlangan yoki u endi navbatda yo‘q.", "Ishlov berish boshlandi."),
    "kk": QueueMessages("Кезектен алып тастау", "Сұрау кезекке қосылды. Өңдеу басталмай тұрып, оны кезектен алып тастауға болады.", "Сұрау кезектен алынды.", "Сұрауды өңдеу басталып кетті немесе ол енді кезекте жоқ.", "Өңдеу басталды."),
}


def queue_messages(language: str) -> QueueMessages:
    return _TRANSLATIONS.get(language, _TRANSLATIONS["en"])
