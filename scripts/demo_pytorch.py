import numpy as np                                                                                            
import torch                                                                                                  
import torch.nn as nn                                                                                         
import urllib.request                                                                                         
import matplotlib.pyplot as plt                                                                               
                                                                                                                
  # Download dataset                                                                                            
url = "https://drive.google.com/uc?export=download&id=1COa2Dc0St327gKyk3ar6XLqWvvWlOprL"                      
filename = "xor_dataset.csv"                                                                                  
urllib.request.urlretrieve(url, filename)                                                                     
                                                                                                                
  # Load data                                                                                                   
data = np.loadtxt(filename, delimiter=",", skiprows=1)                                                        
X = data[:, :2]                                                                                               
y = data[:, 2:3]                                                                                              
                                                                                                                
X_t = torch.tensor(X, dtype=torch.float32)                                                                    
y_t = torch.tensor(y, dtype=torch.float32)                                                                    
                                                                                                                
class XORNet(nn.Module):                                                                                      
    def __init__(self):                                                                                       
        super().__init__()                                                                                    
        self.fc1 = nn.Linear(2, 2)                                                                            
        self.fc2 = nn.Linear(2, 1)                                                                            
        self.sigmoid = nn.Sigmoid()                                                                           
                                                                                                                
    def forward(self, x):                                                                                     
        x = self.sigmoid(self.fc1(x))                                                                         
        x = self.sigmoid(self.fc2(x))                                                                         
        return x                                                                                              
                                                                                                                
  # Match NumPy init                                                                                            
np.random.seed(42)                                                                                            
W1 = np.random.randn(2, 2)                                                                                    
b1 = np.zeros((1, 2))                                                                                         
W2 = np.random.randn(2, 1)                                                                                    
b2 = np.zeros((1, 1))                                                                                         
                                                                                                                
model = XORNet()                                                                                              
with torch.no_grad():                                                                                         
    model.fc1.weight.copy_(torch.tensor(W1.T, dtype=torch.float32))  # Linear uses (out, in)                  
    model.fc1.bias.copy_(torch.tensor(b1.flatten(), dtype=torch.float32))                                     
    model.fc2.weight.copy_(torch.tensor(W2.T, dtype=torch.float32))                                           
    model.fc2.bias.copy_(torch.tensor(b2.flatten(), dtype=torch.float32))                                     
                                                                                                                
criterion = nn.MSELoss()                                                                                      
optimizer = torch.optim.SGD(model.parameters(), lr=0.005)                                                     
                                                                                                                
epochs = 200
losses = []                                                                                                   
                                                                                                                
for epoch in range(epochs):                                                                                   
    y_hat = model(X_t)                                                                                        
    loss = criterion(y_hat, y_t)                                                                              
    losses.append(loss.item())                                                                                
                                                                                                                
    optimizer.zero_grad()                                                                                     
    loss.backward()                                                                                           
    optimizer.step()                                                                                          
                                                                                                                
with torch.no_grad():                                                                                         
    y_hat = model(X_t)                                                                                        
    preds = (y_hat > 0.5).float()                                                                             
    accuracy = (preds == y_t).float().mean().item()                                                           
                                                                                                                
print("Training accuracy:", accuracy)                                                                         
                                                                                                                
plt.plot(losses)                                                                                              
plt.title("Training Loss")                                                                                    
plt.xlabel("Epoch")                                                                                           
plt.ylabel("MSE")                                                                                             
plt.show()                                                                                                    
                                                                                                                
print("Sample Results:")                                                                                      
sample = torch.cat([X_t[:10], y_t[:10], y_hat[:10].round(decimals=3)], dim=1)                                 
print(sample.numpy())